"""Generate replies in-process with transformers on one GPU: the route the stock Halo image runs and training uses.

Rows go longest first into batches sized from the GPU memory left after loading and the model's KV cache per token,
with the batch's padded prompt capped for the prefill; a batch that runs out of memory is split in half and retried.
At temperature 0 decoding is greedy.
"""

import time

import torch
from transformers import AutoModelForImageTextToText, AutoTokenizer

# Share of free memory after loading that the KV cache of one batch may take; each row reserves max_tokens, since one
# reply that loops to the limit grows every row's cache.
KV_SHARE = 0.6
# Padded prompt tokens prefilled in one batch: the prefill's activations, not the cache, bound a batch of long rows.
# On an H100, ``probe_prefill`` passed 160,000 on every batch of the frozen held-out split (largest padded prompt
# 158,375 tokens, peak 54.8 GiB); about 290k ran out of memory. The cap holds for every run, since batch makeup touches
# bf16 sums; a larger one is adopted only after ``probe_prefill`` passes it on the items.
PREFILL_TOKENS = 160_000
# Reply tokens a probe batch decodes after its prefill: enough to start the cache's growth, not to answer.
PROBE_REPLY_TOKENS = 16


class LocalModel:
    """A Hub id or local checkpoint loaded on one GPU; ``complete_many`` answers a list of chats."""

    def __init__(self, model_path: str, batch_tokens: int = 0, prefill_tokens: int = 0):
        """``batch_tokens`` caps the padded prompt-plus-reply tokens of a batch, 0 sizing it from free memory;
        ``prefill_tokens`` caps its padded prompt, 0 meaning ``PREFILL_TOKENS``."""
        self.model = model_path
        self.prefill_tokens = prefill_tokens or PREFILL_TOKENS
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
        """Longest first; a batch grows while its padded prompts plus replies fit ``batch_tokens`` and its padded
        prompts fit ``prefill_tokens``."""
        batch: list[tuple[str, list[int]]] = []
        for key, ids in sorted(encoded, key=lambda e: -len(e[1])):
            prompt = len(batch[0][1]) if batch else len(ids)
            rows = len(batch) + 1
            if batch and (rows * (prompt + max_tokens) > self.batch_tokens or rows * prompt > self.prefill_tokens):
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
        out = None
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
        if out is not None:
            return out[:, width:].tolist(), time.monotonic() - start
        # Retried only here, outside the except block: inside it the traceback still holds the failed batch's tensors.
        del input_ids, mask
        torch.cuda.empty_cache()
        half = len(batch) // 2
        first, t1 = self._generate(batch[:half], sampling, max_tokens, seed)
        second, t2 = self._generate(batch[half:], sampling, max_tokens, seed)
        return first + second, t1 + t2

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

    def probe_prefill(self, jobs: list[tuple[str, list[dict]]], max_tokens: int) -> dict:
        """Whether this GPU holds every batch ``complete_many`` would form from ``jobs`` at ``prefill_tokens`` whose
        padded prompt exceeds the measured ``PREFILL_TOKENS``: each is prefilled and decodes ``PROBE_REPLY_TOKENS``,
        with no split on out-of-memory. Returns the verdict, the batches probed, the largest padded prompt and the
        peak memory in GiB."""
        encoded = [(key, self._encode(messages)) for key, messages in jobs]
        torch.cuda.reset_peak_memory_stats()
        probed, largest, fits = 0, 0, True
        for batch in self._batches(encoded, max_tokens):
            width = max(len(ids) for _, ids in batch)
            if len(batch) * width <= PREFILL_TOKENS:
                continue
            probed, largest = probed + 1, max(largest, len(batch) * width)
            input_ids = torch.tensor([[self.pad] * (width - len(ids)) + ids for _, ids in batch], device="cuda")
            mask = torch.tensor([[0] * (width - len(ids)) + [1] * len(ids) for _, ids in batch], device="cuda")
            try:
                with torch.inference_mode():
                    self.net.generate(
                        input_ids=input_ids,
                        attention_mask=mask,
                        max_new_tokens=PROBE_REPLY_TOKENS,
                        min_new_tokens=PROBE_REPLY_TOKENS,
                        pad_token_id=self.pad,
                        do_sample=False,
                    )
            except torch.OutOfMemoryError:
                fits = False
            if not fits:
                break
        return {
            "prefill_tokens": self.prefill_tokens,
            "fits": fits,
            "batches_probed": probed,
            "largest_padded_prompt": largest,
            "peak_gib": round(torch.cuda.max_memory_allocated() / 2**30, 2),
            "batch_tokens": self.batch_tokens,
        }
