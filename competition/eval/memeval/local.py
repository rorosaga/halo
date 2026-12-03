"""Generate replies in-process with transformers on one GPU: the reference route, the one the stock Halo image runs.

Rows go longest first into batches sized from the GPU memory left after loading and the model's KV cache per token;
a batch that runs out of memory is split in half and retried. At temperature 0 decoding is greedy.
"""

import time

import torch
from transformers import AutoModelForImageTextToText, AutoTokenizer

# Reply tokens each row reserves in the batch budget: base replies measured at most 1,523 tokens (20 items); a longer
# reply still runs to max_tokens, and the memory headroom below absorbs it.
REPLY_RESERVE = 2048
# Share of free memory after loading that the KV cache of one batch may take.
KV_SHARE = 0.6


class LocalModel:
    """A Hub id or local checkpoint loaded on one GPU; ``complete_many`` answers a list of chats."""

    def __init__(self, model_path: str, batch_tokens: int = 0):
        """``batch_tokens`` caps the padded prompt-plus-reply tokens of a batch; 0 sizes it from free memory."""
        self.model = model_path
        self.tokenizer = AutoTokenizer.from_pretrained(model_path)
        self.net, self.attention = self._load(model_path)
        self.net.eval()
        eos = self.net.generation_config.eos_token_id
        self.eos = set(eos if isinstance(eos, list) else [eos if eos is not None else self.tokenizer.eos_token_id])
        self.pad = self.tokenizer.pad_token_id if self.tokenizer.pad_token_id is not None else min(self.eos)
        self.batch_tokens = batch_tokens or self._budget()

    @staticmethod
    def _load(model_path: str):
        """FlashAttention-2 where the image has it (both Halo images do), else SDPA; returns (model, backend name)."""
        for attention in ("flash_attention_2", "sdpa"):
            try:
                net = AutoModelForImageTextToText.from_pretrained(
                    model_path, dtype=torch.bfloat16, device_map="cuda", attn_implementation=attention
                )
            except (ImportError, ValueError):
                continue
            return net, attention
        raise RuntimeError(f"{model_path} loads with neither flash_attention_2 nor sdpa")

    def _budget(self) -> int:
        text = self.net.config.get_text_config()
        head_dim = getattr(text, "head_dim", None) or text.hidden_size // text.num_attention_heads
        kv_bytes = 2 * text.num_hidden_layers * text.num_key_value_heads * head_dim * self.net.dtype.itemsize
        free, _ = torch.cuda.mem_get_info()
        return int(free * KV_SHARE / kv_bytes)

    def _encode(self, messages: list[dict]) -> list[int]:
        text = self.tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
        return self.tokenizer(text, add_special_tokens=False)["input_ids"]

    def _batches(self, encoded: list[tuple[str, list[int]]], max_tokens: int):
        """Longest first; a batch grows while its padded prompts plus reserved replies fit ``batch_tokens``."""
        reserve = min(max_tokens, REPLY_RESERVE)
        batch: list[tuple[str, list[int]]] = []
        for key, ids in sorted(encoded, key=lambda e: -len(e[1])):
            width = (len(batch[0][1]) if batch else len(ids)) + reserve
            if batch and (len(batch) + 1) * width > self.batch_tokens:
                yield batch
                batch = []
            batch.append((key, ids))
        if batch:
            yield batch

    def _generate(self, batch, sampling: dict, max_tokens: int, seed: int):
        """(rows of new token ids, seconds) for one batch; on out-of-memory, the two halves one after the other."""
        width = max(len(ids) for _, ids in batch)
        input_ids = torch.tensor([[self.pad] * (width - len(ids)) + ids for _, ids in batch], device="cuda")
        mask = torch.tensor([[0] * (width - len(ids)) + [1] * len(ids) for _, ids in batch], device="cuda")
        torch.manual_seed(seed)
        start = time.monotonic()
        try:
            with torch.inference_mode():
                out = self.net.generate(
                    input_ids=input_ids,
                    attention_mask=mask,
                    max_new_tokens=max_tokens,
                    pad_token_id=self.pad,
                    **sampling,
                )
        except torch.OutOfMemoryError:
            if len(batch) == 1:
                raise
            del input_ids, mask
            torch.cuda.empty_cache()
            half = len(batch) // 2
            first, t1 = self._generate(batch[:half], sampling, max_tokens, seed)
            second, t2 = self._generate(batch[half:], sampling, max_tokens, seed)
            return first + second, t1 + t2
        return out[:, width:].tolist(), time.monotonic() - start

    def complete_many(self, jobs: list[tuple[str, list[dict]]], *, temperature, top_p, max_tokens, seed):
        """Yield (key, reply) for each (key, messages) job, a batch at a time; reply as ``ChatClient.complete``."""
        encoded = [(key, self._encode(messages)) for key, messages in jobs]
        sampling = {"do_sample": False}
        if temperature > 0:
            sampling = {"do_sample": True, "temperature": temperature, "top_p": top_p}
        for batch in self._batches(encoded, max_tokens):
            rows, seconds = self._generate(batch, sampling, max_tokens, seed)
            for (key, ids), row in zip(batch, rows, strict=True):
                stop = next((i for i, tok in enumerate(row) if tok in self.eos), None)
                tokens = row if stop is None else row[:stop]
                yield (
                    key,
                    {
                        "content": self.tokenizer.decode(tokens, skip_special_tokens=True),
                        "tool_calls": [],
                        "finish_reason": "length" if stop is None else "stop",
                        "usage": {"prompt_tokens": len(ids), "completion_tokens": len(tokens) + (stop is not None)},
                        "latency_s": round(seconds, 3),
                        "error": None,
                        "batch_rows": len(batch),
                    },
                )
