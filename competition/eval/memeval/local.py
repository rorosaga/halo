"""Generate replies in-process with transformers, for a machine with no inference server (the Halo image).

Rows are batched longest first under a token budget; at temperature 0 decoding is greedy.
"""

import time

import torch
from transformers import AutoModelForImageTextToText, AutoTokenizer


class LocalModel:
    """A Hub id or local checkpoint loaded on one GPU; ``complete_many`` answers a list of chats."""

    def __init__(self, model_path: str, batch_tokens: int):
        self.model, self.batch_tokens = model_path, batch_tokens
        self.tokenizer = AutoTokenizer.from_pretrained(model_path)
        self.net = AutoModelForImageTextToText.from_pretrained(model_path, dtype=torch.bfloat16, device_map="cuda")
        self.net.eval()
        eos = self.net.generation_config.eos_token_id
        self.eos = set(eos if isinstance(eos, list) else [eos if eos is not None else self.tokenizer.eos_token_id])
        self.pad = self.tokenizer.pad_token_id if self.tokenizer.pad_token_id is not None else min(self.eos)

    def _encode(self, messages: list[dict]) -> list[int]:
        text = self.tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
        return self.tokenizer(text, add_special_tokens=False)["input_ids"]

    def _batches(self, encoded: list[tuple[str, list[int]]], max_tokens: int):
        """Longest first; a batch grows while its padded prompt plus reply length fits ``batch_tokens``."""
        batch: list[tuple[str, list[int]]] = []
        for key, ids in sorted(encoded, key=lambda e: -len(e[1])):
            width = (len(batch[0][1]) if batch else len(ids)) + max_tokens
            if batch and (len(batch) + 1) * width > self.batch_tokens:
                yield batch
                batch = []
            batch.append((key, ids))
        if batch:
            yield batch

    def complete_many(self, jobs: list[tuple[str, list[dict]]], *, temperature, top_p, max_tokens, seed):
        """Yield (key, reply) for each (key, messages) job, a batch at a time; reply as ``ChatClient.complete``."""
        encoded = [(key, self._encode(messages)) for key, messages in jobs]
        sampling = {"do_sample": False}
        if temperature > 0:
            sampling = {"do_sample": True, "temperature": temperature, "top_p": top_p}
        for batch in self._batches(encoded, max_tokens):
            width = max(len(ids) for _, ids in batch)
            input_ids = torch.tensor([[self.pad] * (width - len(ids)) + ids for _, ids in batch], device="cuda")
            mask = torch.tensor([[0] * (width - len(ids)) + [1] * len(ids) for _, ids in batch], device="cuda")
            torch.manual_seed(seed)
            start = time.monotonic()
            with torch.inference_mode():
                out = self.net.generate(
                    input_ids=input_ids,
                    attention_mask=mask,
                    max_new_tokens=max_tokens,
                    pad_token_id=self.pad,
                    **sampling,
                )
            latency = round(time.monotonic() - start, 3)
            for (key, ids), row in zip(batch, out[:, width:].tolist(), strict=True):
                stop = next((i for i, tok in enumerate(row) if tok in self.eos), None)
                tokens = row if stop is None else row[:stop]
                yield (
                    key,
                    {
                        "content": self.tokenizer.decode(tokens, skip_special_tokens=True),
                        "tool_calls": [],
                        "finish_reason": "length" if stop is None else "stop",
                        "usage": {"prompt_tokens": len(ids), "completion_tokens": len(tokens) + (stop is not None)},
                        "latency_s": latency,
                        "error": None,
                    },
                )
