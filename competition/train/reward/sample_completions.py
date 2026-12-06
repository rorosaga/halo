"""Sample N completions per prompt from the merged SFT model with vLLM (runs in the Halo vLLM image on Modal).

Usage: python sample_completions.py MODEL_DIR PROMPTS.jsonl OUT.jsonl [--n 8] [--max_model_len 16384]
Writes {"id", "prompt", "completions": [[{"role": "assistant", "content": ...}], ...]} per prompt.

Rendering: vLLM reads the merged folder's tekken.json (tokenizer_mode auto -> mistral_common), not the trainer's
configs/ministral3-train.jinja. The two give the same tokens whenever the conversation opens with a system turn (MEASURED
7 Dec on all 2,275 RL prompts, and tests/test_sample_render.py). Without one, the base's template adds its default
system prompt and the trainer's does not, so such a row would be sampled off-policy: require_system refuses it.
"""

import argparse
import json
import sys
import time
from pathlib import Path


def require_system(rows: list[dict]) -> None:
    """Stop when any prompt does not open with a non-empty system turn (the one case where the renderers differ)."""
    bad = [
        row["id"]
        for row in rows
        if not row["prompt"] or row["prompt"][0]["role"] != "system" or not row["prompt"][0]["content"]
    ]
    if bad:
        sys.exit(
            f"{len(bad)} prompts open without a system turn, which vLLM and the trainer render differently: {bad[:5]}"
        )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("model")
    parser.add_argument("prompts")
    parser.add_argument("out")
    parser.add_argument("--n", type=int, default=8)
    parser.add_argument("--temperature", type=float, default=1.0)
    parser.add_argument("--max_tokens", type=int, default=2048)
    parser.add_argument("--max_model_len", type=int, default=16384)
    args = parser.parse_args()
    rows = [json.loads(line) for line in Path(args.prompts).read_text(encoding="utf-8").splitlines() if line.strip()]
    require_system(rows)
    from vllm import LLM, SamplingParams  # noqa: PLC0415 (the vLLM image only; the guard runs without it)

    start = time.time()
    llm = LLM(model=args.model, max_model_len=args.max_model_len, enable_prefix_caching=True, seed=42)
    params = SamplingParams(n=args.n, temperature=args.temperature, max_tokens=args.max_tokens, seed=42)
    loaded = time.time()
    outputs = llm.chat([row["prompt"] for row in rows], params)
    seconds, stop, cut, lengths = time.time() - loaded, 0, 0, []
    with open(args.out, "w", encoding="utf-8") as out:
        for row, result in zip(rows, outputs, strict=True):
            # A completion cut at max_tokens has no end and would train without a stop token: leave it out.
            done = [o.text for o in result.outputs if o.finish_reason == "stop"]
            stop, cut = stop + len(done), cut + len(result.outputs) - len(done)
            lengths += [len(o.token_ids) for o in result.outputs]
            completions = [[{"role": "assistant", "content": text}] for text in done]
            out.write(
                json.dumps({"id": row["id"], "prompt": row["prompt"], "completions": completions}, ensure_ascii=False)
                + "\n"
            )
    tokens = sum(lengths)
    stats = {
        "prompts": len(rows), "kept": stop, "cut": cut, "tokens_out": tokens,
        "median_tokens": sorted(lengths)[len(lengths) // 2] if lengths else 0,
        "load_s": round(loaded - start), "generate_s": round(seconds), "tokens_per_s": round(tokens / max(seconds, 1e-9)),
    }  # fmt: skip
    sys.stdout.write(f"[hc] sample {json.dumps(stats)}\n")


if __name__ == "__main__":
    main()
