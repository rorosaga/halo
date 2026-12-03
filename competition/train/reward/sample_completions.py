"""Sample N completions per prompt from the merged SFT model with vLLM (runs in the Halo vLLM image on Modal).

Usage: python sample_completions.py MODEL_DIR PROMPTS.jsonl OUT.jsonl [--n 8] [--max_model_len 16384]
Writes {"id", "prompt", "completions": [[{"role": "assistant", "content": ...}], ...]} per prompt.
"""

import argparse
import json
from pathlib import Path

from vllm import LLM, SamplingParams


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
    llm = LLM(model=args.model, max_model_len=args.max_model_len, enable_prefix_caching=True, seed=42)
    params = SamplingParams(n=args.n, temperature=args.temperature, max_tokens=args.max_tokens, seed=42)
    outputs = llm.chat([row["prompt"] for row in rows], params)
    with open(args.out, "w", encoding="utf-8") as out:
        for row, result in zip(rows, outputs, strict=True):
            # A completion cut at max_tokens has no end and would train without a stop token: leave it out.
            done = [o.text for o in result.outputs if o.finish_reason == "stop"]
            completions = [[{"role": "assistant", "content": text}] for text in done]
            out.write(
                json.dumps({"id": row["id"], "prompt": row["prompt"], "completions": completions}, ensure_ascii=False)
                + "\n"
            )


if __name__ == "__main__":
    main()
