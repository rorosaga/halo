"""Write the JSONL sets Halo's `scripts/environments/inference/eval_env.py` grades for math and general knowledge:
GSM8K test[:250] (answer reduced to the number after '####') and a seeded MMLU-Pro test sample (`options` renamed to
`choices`, `answer_index` turned into a letter A-J). Rows come from the HF datasets-server rows API over urllib.

  python competition/eval/general/prep_halo_sets.py --out "$HALO_SCRATCH/memeval/general" --seed 0
"""

import argparse
import json
import random
import shlex
import string
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROWS_API = "https://datasets-server.huggingface.co/rows"
PAGE = 100
GSM8K_N = 250
MMLU_PRO_N = 300


def fetch_page(dataset: str, config: str, split: str, offset: int, length: int = PAGE, retries: int = 5) -> dict:
    query = urllib.parse.urlencode(
        {"dataset": dataset, "config": config, "split": split, "offset": offset, "length": length}
    )
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(f"{ROWS_API}?{query}", timeout=120) as resp:
                page = json.loads(resp.read())
            break
        except urllib.error.HTTPError as exc:
            if exc.code not in (429, 500, 502, 503, 504) or attempt == retries:
                raise
            time.sleep(2**attempt)
    truncated = [r["row_idx"] for r in page["rows"] if r.get("truncated_cells")]
    if truncated:
        raise ValueError(f"{dataset} rows {truncated} came back with truncated cells")
    return page


def gsm8k_rows() -> list[dict]:
    rows = []
    for offset in range(0, GSM8K_N, PAGE):
        page = fetch_page("openai/gsm8k", "main", "test", offset, min(PAGE, GSM8K_N - offset))
        rows += [
            {
                "id": f"gsm8k-test-{r['row_idx']}",
                "question": r["row"]["question"],
                "answer": final_number(r["row"]["answer"]),
            }
            for r in page["rows"]
        ]
    if len(rows) != GSM8K_N:
        raise ValueError(f"expected {GSM8K_N} GSM8K rows, got {len(rows)}")
    return rows


def final_number(solution: str) -> str:
    """The number after GSM8K's '####', thousands separators dropped."""
    if solution.count("####") != 1:
        raise ValueError(f"GSM8K answer without exactly one '####': {solution[-80:]!r}")
    number = solution.split("####")[1].strip().replace(",", "")
    float(number)
    return number


def mmlu_pro_rows(seed: int) -> list[dict]:
    total = fetch_page("TIGER-Lab/MMLU-Pro", "default", "test", 0, 1)["num_rows_total"]
    wanted = sorted(random.Random(seed).sample(range(total), MMLU_PRO_N))
    offsets = sorted({i // PAGE * PAGE for i in wanted})
    with ThreadPoolExecutor(max_workers=4) as pool:
        pages = pool.map(lambda o: fetch_page("TIGER-Lab/MMLU-Pro", "default", "test", o), offsets)
        by_idx = {r["row_idx"]: r["row"] for page in pages for r in page["rows"]}
    return [mmlu_pro_row(by_idx[i]) for i in wanted]


def mmlu_pro_row(row: dict) -> dict:
    """``options`` as ``choices`` and ``answer_index`` as its letter, checked against the release's own letter."""
    letter = string.ascii_uppercase[row["answer_index"]]
    if not 0 <= row["answer_index"] < len(row["options"]) <= 10 or letter != row["answer"]:
        raise ValueError(
            f"MMLU-Pro {row['question_id']}: answer_index {row['answer_index']} vs answer "
            f"{row['answer']!r} over {len(row['options'])} options"
        )
    return {
        "id": f"mmlu-pro-{row['question_id']}",
        "question": row["question"],
        "choices": row["options"],
        "answer": letter,
        "category": row["category"],
    }


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def eval_commands(gsm8k: Path, mmlu: Path) -> list[str]:
    script = "python scripts/environments/inference/eval_env.py"
    common = "--base_url $BASE_URL --model $MODEL --num_examples 0 --temperature 0"
    q = shlex.quote
    return [
        f"{script} --env_type exam_qa --dataset {q(str(mmlu))} --prompt_field question --answer_field answer "
        f"--context_fields choices --group_by category {common} --output_path mmlu_pro.json",
        f"{script} --env_type exam_qa --dataset {q(str(gsm8k))} --prompt_field question --answer_field answer "
        f"{common} --output_path gsm8k.json",
        f"{script} --env_type native_math --dataset {q(str(gsm8k))} --prompt_field question --answer_field answer "
        f"{common} --output_path gsm8k_tools.json",
    ]


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", required=True)
    p.add_argument("--seed", type=int, default=0, help="seed of the MMLU-Pro sample")
    args = p.parse_args(argv)
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    gsm8k, mmlu = out / "gsm8k_test250.jsonl", out / f"mmlu_pro_test300_seed{args.seed}.jsonl"
    write_jsonl(gsm8k, gsm8k_rows())
    write_jsonl(mmlu, mmlu_pro_rows(args.seed))
    print(f"wrote {gsm8k} and {mmlu}\nrun inside the Halo image from the repo root (paths must be visible there):")
    print("\n".join(eval_commands(gsm8k, mmlu)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
