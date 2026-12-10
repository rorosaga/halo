"""Models kept in the bucket as adapters only: STACK.json beside an adapter names a merged base folder and the LoRA
adapters to merge onto it in order, and the job that trains on the model or reads it builds the merged folder on its own
disk. An adapter is 0.4 GB and a merged folder 18 GB, of the 100 GB the account holds.

  python3 adapter_stack.py stack OUT BASE ADAPTER [ADAPTER ...]   describe a model of adapters already in the bucket
  python3 adapter_stack.py mark RUN_DIR START --saves N           after a training run from START: give each of its N
                                                                  checkpoints its STACK.json and DONE
  python3 adapter_stack.py resolve MODEL                          print the folder to load: MODEL itself when it holds
                                                                  no STACK.json, else its merged folder, built once

Each adapter is merged as interp.lora_blend_folders does at coefficient 1 (float32, cast once to the base's dtype), and
cast before the next one, since the next one was trained on the cast weights.
"""

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

STACK, DONE = "STACK.json", "DONE"
LOCAL = Path("/tmp/stacks")
ADAPTER_FILES = ("adapter_model.safetensors", "adapter_config.json")


def require_adapter(folder: Path) -> dict:
    """The adapter's config, when the folder holds a whole saved adapter."""
    missing = [f for f in ADAPTER_FILES if not (folder / f).is_file() or not (folder / f).stat().st_size]
    if missing:
        raise ValueError(f"{folder} is not a saved adapter: {missing} missing or empty")
    return json.loads((folder / "adapter_config.json").read_text())


def stack_of(model: str | Path) -> dict:
    """{"base", "adapters"} of a model: its STACK.json, or itself as a merged base."""
    path = Path(model, STACK)
    return json.loads(path.read_text()) if path.is_file() else {"base": str(model), "adapters": []}


def write_stack(out: Path, stack: dict) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / STACK).write_text(json.dumps(stack, indent=1) + "\n")
    (out / DONE).write_text(f"adapters only: {STACK} names the base and {len(stack['adapters'])} adapters\n")


def mark(run_dir: Path, start: str, saves: int) -> list[Path]:
    """Write STACK.json and DONE into every checkpoint of a run that started from ``start``; raises, with nothing
    written, when the run did not leave ``saves`` whole adapters."""
    checkpoints = sorted(run_dir.glob("checkpoint-*"), key=lambda p: int(p.name.rsplit("-", 1)[1]))
    if len(checkpoints) != saves:
        raise ValueError(f"{run_dir} holds {[p.name for p in checkpoints]}, not {saves} checkpoints")
    for c in checkpoints:
        require_adapter(c)
    below = stack_of(start)
    for c in checkpoints:
        write_stack(c, {"base": below["base"], "adapters": [*below["adapters"], str(c)]})
    return checkpoints


def local_folder(stack: dict, local: Path) -> Path:
    """Where the merged model goes: named by the base, the adapters' order and their content, so a changed adapter
    never finds an old build."""
    digest = hashlib.sha256(json.dumps(stack, sort_keys=True).encode())
    for adapter in stack["adapters"]:
        for name in ADAPTER_FILES:
            digest.update(hashlib.sha256(Path(adapter, name).read_bytes()).digest())
    return local / digest.hexdigest()[:16]


def resolve(model: str, local: Path = LOCAL) -> str:
    """The folder (or Hub id) to load for ``model``."""
    if not Path(model, STACK).is_file():
        if Path(model, "adapter_config.json").is_file():
            raise ValueError(f"{model} is an adapter without {STACK}: run adapter_stack.py mark or stack first")
        return model
    stack = stack_of(model)
    base_name = Path(stack["base"]).name
    for i, adapter in enumerate(stack["adapters"]):
        trained_on = Path(require_adapter(Path(adapter))["base_model_name_or_path"]).name
        if (trained_on == base_name) != (i == 0):  # only the first adapter was trained on the base itself
            raise ValueError(f"{adapter}, number {i + 1} on {base_name}, was trained on {trained_on}: wrong stack")
    out = local_folder(stack, local)
    if (out / DONE).is_file():
        return str(out)
    import torch  # noqa: PLC0415  in the images, not on a host that only writes a STACK.json
    from interp import lora_blend_folders  # noqa: PLC0415

    shutil.rmtree(out, ignore_errors=True)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    below = local / f"{out.name}-0"  # the base read once from the mount
    shutil.rmtree(below, ignore_errors=True)
    shutil.copytree(stack["base"], below, ignore=shutil.ignore_patterns(DONE, "FAILED", "original_adapter_config"))
    for i, adapter in enumerate(stack["adapters"], 1):
        point = out if i == len(stack["adapters"]) else local / f"{out.name}-{i}"
        shutil.rmtree(point, ignore_errors=True)
        trained_on = Path(require_adapter(Path(adapter))["base_model_name_or_path"]).name
        n = lora_blend_folders(below, [(adapter, 1.0)], point, device=device, s_name=trained_on)
        sys.stderr.write(f"merged {adapter} ({n} tensors) into {point}\n")
        shutil.rmtree(below)
        below = point
    (out / DONE).write_text(json.dumps(stack) + "\n")
    return str(out)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("stack")
    s.add_argument("out", type=Path)
    s.add_argument("base")
    s.add_argument("adapters", nargs="+")
    m = sub.add_parser("mark")
    m.add_argument("run_dir", type=Path)
    m.add_argument("start")
    m.add_argument("--saves", type=int, required=True)
    sub.add_parser("resolve").add_argument("model")
    args = ap.parse_args()
    if args.cmd == "stack":
        for a in args.adapters:
            require_adapter(Path(a))
        write_stack(args.out, {"base": args.base, "adapters": args.adapters})
    elif args.cmd == "mark":
        sys.stdout.write("\n".join(str(c) for c in mark(args.run_dir, args.start, args.saves)) + "\n")
    else:
        sys.stdout.write(resolve(args.model) + "\n")


if __name__ == "__main__":
    main()
