"""Refuse a Hugging Face lane when the account's private storage has too little room for what it will write.

A job whose bucket writes pass the limit still ends COMPLETED and its files are simply absent, so hf_jobs.sh asks
before it submits. Used storage is summed from the file listings (a bucket's summary size lags behind deletions):
every private bucket, plus the current revision of every private model, dataset and Space. GB is 10^9 bytes.

  python competition/train/hf_storage.py NAMESPACE LIMIT_GB GB_EACH COUNT    exit 1 when GB_EACH x COUNT does not fit
"""

import argparse
import sys

GB = 10**9


def used_bytes(api, namespace: str) -> int:
    total = 0
    for bucket in api.list_buckets(namespace=namespace):
        if bucket.private:
            total += sum(f.size for f in api.list_bucket_tree(bucket.id, recursive=True) if f.type == "file")
    for repo_type, repos in (("model", api.list_models), ("dataset", api.list_datasets), ("space", api.list_spaces)):
        for repo in repos(author=namespace):
            if repo.private:
                info = api.repo_info(repo.id, repo_type=repo_type, files_metadata=True)
                total += sum(f.size or 0 for f in info.siblings)
    return total


def verdict(used: int, limit_gb: float, need_gb: float) -> tuple[bool, str]:
    free_gb = limit_gb - used / GB
    ok = free_gb >= need_gb
    numbers = f"used {used / GB:.1f} GB of {limit_gb:g}, free {free_gb:.1f} GB, needed {need_gb:g} GB"
    return ok, f"private storage {'ok' if ok else 'TOO FULL, nothing submitted'}: {numbers}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("namespace")
    parser.add_argument("limit_gb", type=float)
    parser.add_argument("gb_each", type=float)
    parser.add_argument("count", type=float)
    args = parser.parse_args()
    from huggingface_hub import HfApi  # noqa: PLC0415 (only the command needs it; the tests pass their own api)

    ok, message = verdict(used_bytes(HfApi(), args.namespace), args.limit_gb, args.gb_each * args.count)
    sys.stderr.write(message + "\n")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
