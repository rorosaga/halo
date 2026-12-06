"""Weight interpolation between two merged checkpoints of one base: W(a) = REC + a * (CAND - REC).

Done tensor by tensor in float32, cast back to the stored dtype (bf16), one output shard in memory at a time. The
output keeps REC's shard layout and index; every non-weight file (config, tokenizer, template) comes from REC. Keys,
shapes and dtypes must match exactly, else nothing is written. Used by modal_app.interpolate; the maths is here so a
test can run it on small tensors.
"""

import json
import shutil
from pathlib import Path

import torch
from safetensors import safe_open
from safetensors.torch import save_file

INDEX = "model.safetensors.index.json"
SINGLE = "model.safetensors"


def lerp(rec: torch.Tensor, cand: torch.Tensor, a: float) -> torch.Tensor:
    """REC + a * (CAND - REC) in float32, cast to REC's dtype; a=0 and a=1 return REC and CAND bit for bit."""
    if rec.shape != cand.shape or rec.dtype != cand.dtype:
        raise ValueError(f"mismatch: {tuple(rec.shape)} {rec.dtype} vs {tuple(cand.shape)} {cand.dtype}")
    if a == 0.0 or not rec.is_floating_point():
        return rec.clone()
    if a == 1.0:
        return cand.clone()
    r, c = rec.float(), cand.float()
    return (r + a * (c - r)).to(rec.dtype)


def _weight_map(folder: Path) -> dict[str, str]:
    if (folder / INDEX).is_file():
        return json.loads((folder / INDEX).read_text())["weight_map"]
    with safe_open(folder / SINGLE, "pt") as fh:
        return dict.fromkeys(fh.keys(), SINGLE)  # noqa: SIM118 (safetensors handle, not a dict)


def _headers(folder: Path, wmap: dict[str, str]) -> dict[str, tuple[tuple[int, ...], str]]:
    out = {}
    for shard in sorted(set(wmap.values())):
        with safe_open(folder / shard, "pt") as fh:
            for key in fh.keys():  # noqa: SIM118
                sl = fh.get_slice(key)
                out[key] = (tuple(sl.get_shape()), sl.get_dtype())
    return out


def check_compatible(rec_dir: Path, cand_dir: Path) -> dict[str, str]:
    """Return REC's weight map after proving the two folders hold the same keys, shapes and dtypes."""
    rec_map, cand_map = _weight_map(rec_dir), _weight_map(cand_dir)
    if set(rec_map) != set(cand_map):
        only_rec, only_cand = sorted(set(rec_map) - set(cand_map)), sorted(set(cand_map) - set(rec_map))
        raise ValueError(f"key sets differ: only REC {only_rec[:3]} ({len(only_rec)}), only CAND {only_cand[:3]}")
    rec_h, cand_h = _headers(rec_dir, rec_map), _headers(cand_dir, cand_map)
    bad = [k for k in rec_h if rec_h[k] != cand_h.get(k)]
    if bad:
        raise ValueError(
            f"{len(bad)} tensors differ in shape or dtype, first {bad[0]}: {rec_h[bad[0]]} vs {cand_h[bad[0]]}"
        )
    return rec_map


def interpolate(rec_dir: str | Path, cand_dir: str | Path, out_dir: str | Path, a: float) -> int:
    """Write W(a) to out_dir and return the number of tensors written."""
    rec_dir, cand_dir, out_dir = Path(rec_dir), Path(cand_dir), Path(out_dir)
    if not 0.0 <= a <= 1.0:
        raise ValueError(f"a must be in [0, 1], got {a}")
    rec_map = check_compatible(rec_dir, cand_dir)  # raises before anything is written
    cand_map = _weight_map(cand_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for src in rec_dir.iterdir():  # config, tokenizer, template, index: all REC's
        if src.is_file() and src.suffix != ".safetensors" and src.name not in ("DONE", "FAILED"):
            shutil.copy(src, out_dir / src.name)
    n = 0
    for shard in sorted(set(rec_map.values())):
        tensors = {}
        with safe_open(rec_dir / shard, "pt") as rec_fh:
            for key in rec_fh.keys():  # noqa: SIM118
                with safe_open(cand_dir / cand_map[key], "pt") as cand_fh:
                    tensors[key] = lerp(rec_fh.get_tensor(key), cand_fh.get_tensor(key), a)
        save_file(tensors, out_dir / shard, metadata={"format": "pt"})
        n += len(tensors)
    return n
