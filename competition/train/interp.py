"""Weight blends of merged checkpoints of one base, the base point REC (or S) plus scaled deltas to other points.

  interpolate: W(a)    = REC + a * (CAND - REC),               a in [0, 1]
  combine:     W(a, b) = S + a * (R1 - S) + b * (R2 - S),       a and b any finite numbers (b > 1 extrapolates)
  lora_blend:  W(a, b) = S + a * D1 + b * D2, with D = (alpha / r) * B @ A the merged update of a LoRA adapter on S

Done tensor by tensor in float32, cast once back to the stored dtype (bf16), one output shard in memory at a time. The
output keeps the base's shard layout and index; every non-weight file (config, tokenizer, template) comes from the base.
Keys, shapes and dtypes must match exactly in every folder, else nothing is written. A point whose coefficients are all 0
is the base, and one with a single coefficient 1 and the rest 0 is that folder, bit for bit. Used by
modal_app.interpolate and modal_app.combine; the maths is here so a test can run it on small tensors.
"""

import hashlib
import json
import math
import shutil
from pathlib import Path

import torch
from safetensors import safe_open
from safetensors.torch import save_file

INDEX = "model.safetensors.index.json"
SINGLE = "model.safetensors"


def blend(base: torch.Tensor, others: list[tuple[torch.Tensor, float]]) -> torch.Tensor:
    """BASE + sum of c * (OTHER - BASE) in float32, cast once to BASE's dtype. Zero coefficients are skipped; all zero
    returns BASE, and a single 1 with the rest 0 returns that OTHER, bit for bit. Non-float tensors are BASE's."""
    for other, _ in others:
        if base.shape != other.shape or base.dtype != other.dtype:
            raise ValueError(f"mismatch: {tuple(base.shape)} {base.dtype} vs {tuple(other.shape)} {other.dtype}")
    live = [(o, c) for o, c in others if c != 0.0]
    if not live or not base.is_floating_point():
        return base.clone()
    if len(live) == 1 and live[0][1] == 1.0:
        return live[0][0].clone()
    b = base.float()
    return _cast_once(base, [(other.float() - b, c) for other, c in live])


def _cast_once(base: torch.Tensor, deltas: list[tuple[torch.Tensor, float]]) -> torch.Tensor:
    """BASE + sum of c * DELTA, accumulated in float32 in the order given, cast once to BASE's dtype."""
    out = base.float().clone()
    for delta, c in deltas:
        out += c * delta
    return out.to(base.dtype)


def lerp(rec: torch.Tensor, cand: torch.Tensor, a: float) -> torch.Tensor:
    """REC + a * (CAND - REC); a=0 and a=1 return REC and CAND bit for bit."""
    return blend(rec, [(cand, a)])


def combine(s: torch.Tensor, r1: torch.Tensor, r2: torch.Tensor, a: float, b: float) -> torch.Tensor:
    """S + a * (R1 - S) + b * (R2 - S); W(0, 0) is S, W(1, 0) is R1 and W(0, 1) is R2, bit for bit."""
    return blend(s, [(r1, a), (r2, b)])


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
    for folder, wmap, headers in ((rec_dir, rec_map, rec_h), (cand_dir, cand_map, cand_h)):
        if set(wmap) != set(headers):
            raise ValueError(f"{folder}: the index and the shards disagree on {sorted(set(wmap) ^ set(headers))[:3]}")
    bad = [k for k in rec_h if rec_h[k] != cand_h.get(k)]
    if bad:
        raise ValueError(
            f"{len(bad)} tensors differ in shape or dtype, first {bad[0]}: {rec_h[bad[0]]} vs {cand_h[bad[0]]}"
        )
    return rec_map


def _start_folder(src_dir: Path, out_dir: Path) -> None:
    """Create out_dir with src_dir's config, tokenizer, template and index: no weights, job markers or ``.tmp`` leftovers
    of a bucket mount. Refuses a folder that already holds anything, whose old shards would pass for this point's."""
    if out_dir.exists() and any(out_dir.iterdir()):
        raise FileExistsError(f"{out_dir} is not empty: give every point its own folder")
    out_dir.mkdir(parents=True, exist_ok=True)
    for src in src_dir.iterdir():
        skip = src.suffix == ".safetensors" or ".tmp" in src.name or src.name in ("DONE", "FAILED")
        if src.is_file() and not skip:
            shutil.copy(src, out_dir / src.name)


def blend_folders(base_dir: str | Path, others: list[tuple[str | Path, float]], out_dir: str | Path) -> int:
    """Write BASE + sum of c * (OTHER - BASE) to out_dir and return the number of tensors written."""
    base_dir, out_dir = Path(base_dir), Path(out_dir)
    others = [(Path(d), float(c)) for d, c in others]
    if not all(math.isfinite(c) for _, c in others):
        raise ValueError(f"coefficients must be finite, got {[c for _, c in others]}")
    for d, _ in others:
        check_compatible(base_dir, d)  # raises before anything is written
    base_map, other_maps = _weight_map(base_dir), [_weight_map(d) for d, _ in others]
    _start_folder(base_dir, out_dir)
    n = 0
    for shard in sorted(set(base_map.values())):
        tensors = {}
        with safe_open(base_dir / shard, "pt") as base_fh:
            for key in base_fh.keys():  # noqa: SIM118
                pairs = []
                for (d, c), omap in zip(others, other_maps, strict=True):
                    with safe_open(d / omap[key], "pt") as fh:
                        pairs.append((fh.get_tensor(key), c))
                tensors[key] = blend(base_fh.get_tensor(key), pairs)
        save_file(tensors, out_dir / shard, metadata={"format": "pt"})
        n += len(tensors)
    return n


def interpolate(rec_dir: str | Path, cand_dir: str | Path, out_dir: str | Path, a: float) -> int:
    """Write W(a) = REC + a * (CAND - REC) to out_dir and return the number of tensors written."""
    if not 0.0 <= a <= 1.0:
        raise ValueError(f"a must be in [0, 1], got {a}")
    return blend_folders(rec_dir, [(cand_dir, a)], out_dir)


def combine_folders(
    s_dir: str | Path, r1_dir: str | Path, r2_dir: str | Path, out_dir: str | Path, a: float, b: float
) -> int:
    """Write W(a, b) = S + a * (R1 - S) + b * (R2 - S) to out_dir and return the number of tensors written."""
    return blend_folders(s_dir, [(r1_dir, a), (r2_dir, b)], out_dir)


# A LoRA adapter trained on S, as PEFT saves it: keys base_model.model.model.language_model.layers.N.<module>.lora_{A,B}
# .weight against S's language_model.model.layers.N.<module>.weight (the merged folders keep the older layout).
LORA_PREFIX = "base_model.model."
LORA_RENAMES = (("model.language_model.", "language_model.model."),)


def lora_target(adapter_key: str) -> tuple[str, str]:
    """(S's weight name, "A" or "B") for one adapter tensor name; ValueError for any other name."""
    for part in ("A", "B"):
        suffix = f".lora_{part}.weight"
        if adapter_key.startswith(LORA_PREFIX) and adapter_key.endswith(suffix):
            name = adapter_key[len(LORA_PREFIX) : -len(suffix)]
            for old, new in LORA_RENAMES:
                if name.startswith(old):
                    name = new + name[len(old) :]
            return f"{name}.weight", part
    raise ValueError(f"not a LoRA A or B weight: {adapter_key}")


def lora_factors(
    adapter_dir: str | Path, s_shapes: dict[str, tuple[tuple[int, ...], str]]
) -> tuple[float, dict[str, tuple[torch.Tensor, torch.Tensor]]]:
    """(alpha / r, {S's weight name: (A, B)}): the merged update of a weight is lora_delta(A, B, scale). Refuses an adapter
    that is not plain LoRA (rsLoRA, DoRA, biases, saved modules), a key that names no weight of S, a missing half, or
    shapes that do not make S's shape."""
    adapter_dir = Path(adapter_dir)
    cfg = json.loads((adapter_dir / "adapter_config.json").read_text())
    if cfg.get("use_rslora") or cfg.get("use_dora") or cfg.get("bias", "none") != "none" or cfg.get("modules_to_save"):
        raise ValueError(f"{adapter_dir}: only plain LoRA is supported")
    if cfg.get("rank_pattern") or cfg.get("alpha_pattern"):
        raise ValueError(f"{adapter_dir}: per-module rank or alpha is not supported")
    scale = float(cfg["lora_alpha"]) / float(cfg["r"])
    halves: dict[str, dict[str, torch.Tensor]] = {}
    with safe_open(adapter_dir / "adapter_model.safetensors", "pt") as fh:
        for key in fh.keys():  # noqa: SIM118
            name, part = lora_target(key)
            if name not in s_shapes:
                raise ValueError(f"{adapter_dir}: {key} names {name}, which S does not have")
            halves.setdefault(name, {})[part] = fh.get_tensor(key)
    out = {}
    for name, ab in halves.items():
        if set(ab) != {"A", "B"}:
            raise ValueError(f"{adapter_dir}: {name} lacks lora_{'A' if 'A' not in ab else 'B'}")
        a, b = ab["A"], ab["B"]
        if a.shape[0] != cfg["r"] or b.shape[1] != cfg["r"] or (b.shape[0], a.shape[1]) != s_shapes[name][0]:
            raise ValueError(f"{adapter_dir}: {name} gives {(b.shape[0], a.shape[1])}, S has {s_shapes[name][0]}")
        out[name] = (a, b)
    return scale, out


def lora_delta(a: torch.Tensor, b: torch.Tensor, scale: float, device: str = "cpu") -> torch.Tensor:
    """(alpha / r) * B @ A in float32 on ``device``."""
    return scale * (b.to(device).float() @ a.to(device).float())


def require_adapter_base(adapter_dir: str | Path, s_name: str) -> str:
    """The base checkpoint ``adapter_config.json`` records, when its folder name is ``s_name``. An adapter trained on
    another checkpoint holds only its update on that one, so S + D would drop what lies between the two: blend the
    merged folders instead (``interpolate``)."""
    trained_on = json.loads((Path(adapter_dir) / "adapter_config.json").read_text()).get("base_model_name_or_path")
    if not trained_on or Path(trained_on).name != s_name:
        raise ValueError(f"{adapter_dir} was trained on {trained_on}, not on {s_name}: blend the merged folders")
    return trained_on


def lora_blend_folders(
    s_dir: str | Path,
    adapters: list[tuple[str | Path, float]],
    out_dir: str | Path,
    device: str = "cpu",
    s_name: str | None = None,
) -> int:
    """Write S + sum of c * D (each adapter's merged update) to out_dir and return the number of tensors written.
    Every adapter must have been trained on S, known by ``s_name`` (default: the name of s_dir). Float32 throughout (no TF32 on a GPU), cast once to S's dtype; a weight no adapter touches, or one whose
    coefficients are all 0, is S's bit for bit. Everything is checked before anything is written."""
    s_dir, out_dir = Path(s_dir), Path(out_dir)
    adapters = [(Path(d), float(c)) for d, c in adapters]
    if not all(math.isfinite(c) for _, c in adapters):
        raise ValueError(f"coefficients must be finite, got {[c for _, c in adapters]}")
    for d, _ in adapters:
        require_adapter_base(d, s_name or s_dir.name)
    s_map = _weight_map(s_dir)
    s_shapes = _headers(s_dir, s_map)
    if torch.cuda.is_available():
        torch.backends.cuda.matmul.allow_tf32 = False
    per_adapter = [(*lora_factors(d, s_shapes), c) for d, c in adapters]  # raises before anything is written
    _start_folder(s_dir, out_dir)
    n = 0
    for shard in sorted(set(s_map.values())):
        tensors = {}
        with safe_open(s_dir / shard, "pt") as fh:
            for key in fh.keys():  # noqa: SIM118
                base = fh.get_tensor(key)
                live = [(scale, f[key], c) for scale, f, c in per_adapter if key in f and c != 0.0]
                if not live or not base.is_floating_point():
                    tensors[key] = base
                    continue
                deltas = [(lora_delta(a, b, scale, device), c) for scale, (a, b), c in live]
                tensors[key] = _cast_once(base.to(device), deltas).cpu()
        save_file(tensors, out_dir / shard, metadata={"format": "pt"})
        n += len(tensors)
    return n


def interpolate_streamed(rec_dir: str | Path, cand_dir: str | Path, out_dir: str | Path, a: float) -> dict[str, str]:
    """``interpolate`` holding one tensor in memory instead of one shard, for a machine short of it. Each output shard
    keeps REC's header and tensor order. Returns the sha256 of every tensor's bytes, by name."""
    if not 0.0 <= a <= 1.0:
        raise ValueError(f"a must be in [0, 1], got {a}")
    rec_dir, cand_dir, out_dir = Path(rec_dir), Path(cand_dir), Path(out_dir)
    rec_map, cand_map = check_compatible(rec_dir, cand_dir), _weight_map(cand_dir)
    _start_folder(rec_dir, out_dir)
    shas = {}
    for shard in sorted(set(rec_map.values())):
        with (rec_dir / shard).open("rb") as fh:
            size = fh.read(8)
            header = fh.read(int.from_bytes(size, "little"))
        entries = {k: v["data_offsets"][0] for k, v in json.loads(header).items() if k != "__metadata__"}
        with safe_open(rec_dir / shard, "pt") as rec_fh, (out_dir / shard).open("wb") as out:
            out.write(size + header)
            for key in sorted(entries, key=entries.get):
                with safe_open(cand_dir / cand_map[key], "pt") as cand_fh:
                    tensor = lerp(rec_fh.get_tensor(key), cand_fh.get_tensor(key), a)
                data = tensor.contiguous().reshape(-1).view(torch.uint8).numpy().tobytes()
                shas[key] = hashlib.sha256(data).hexdigest()
                out.write(data)
    return shas


def tensor_shas(folder: str | Path) -> dict[str, str]:
    """The sha256 of every tensor's bytes in a checkpoint folder, by name."""
    folder, shas = Path(folder), {}
    for key, shard in _weight_map(folder).items():
        with safe_open(folder / shard, "pt") as fh:
            tensor = fh.get_tensor(key)
        shas[key] = hashlib.sha256(tensor.contiguous().reshape(-1).view(torch.uint8).numpy().tobytes()).hexdigest()
    return shas


SAMPLE_PER_TENSOR = 4096
SAMPLE_SHARE = 0.001  # the share of sampled values that may sit one bf16 step apart


def _sample(tensor: torch.Tensor) -> torch.Tensor:
    flat = tensor.reshape(-1)
    n = min(SAMPLE_PER_TENSOR, flat.numel())
    return flat[torch.arange(n) * flat.numel() // max(n, 1)].clone()


def _bf16_steps(tensor: torch.Tensor) -> torch.Tensor:
    """Each bf16 value's place in the order of all bf16 values, so that neighbours differ by 1 (and -0 equals 0)."""
    bits = tensor.view(torch.int16).to(torch.int32)
    return torch.where(bits < 0, -(bits & 0x7FFF), bits)


def save_sample(folder: str | Path, out: str | Path) -> None:
    """Write SAMPLE_PER_TENSOR evenly spaced values of every tensor of ``folder`` to one small file, the reference for
    ``verify_sample`` on another machine."""
    folder, sample = Path(folder), {}
    for key, shard in _weight_map(folder).items():
        with safe_open(folder / shard, "pt") as fh:
            sample[key] = _sample(fh.get_tensor(key))
    save_file(sample, out)


def verify_sample(folder: str | Path, sample: str | Path) -> dict[str, int]:
    """Prove that ``folder`` holds the blend whose values are in ``sample``, though another processor built it: the same
    tensors, no sampled value more than one bf16 step away, and at most SAMPLE_SHARE of them a step away. Returns the
    counts; raises ValueError otherwise. The whole-file sha256 would also refuse a correct blend that one processor
    rounds differently."""
    folder = Path(folder)
    wmap = _weight_map(folder)
    values = stepped = 0
    with safe_open(sample, "pt") as want_fh:
        if set(want_fh.keys()) != set(wmap):
            raise ValueError(f"{folder} and {sample} hold different tensors")
        for key, shard in wmap.items():
            want = want_fh.get_tensor(key)
            with safe_open(folder / shard, "pt") as fh:
                got = _sample(fh.get_tensor(key))
            if got.dtype != want.dtype or got.shape != want.shape:
                raise ValueError(
                    f"{key}: {got.dtype} {tuple(got.shape)}, the sample has {want.dtype} {tuple(want.shape)}"
                )
            if got.dtype == torch.bfloat16:
                steps = (_bf16_steps(got) - _bf16_steps(want)).abs()
            else:
                steps = (got != want).to(torch.int32) * 2  # only bf16 values are rounded
            if steps.numel() and steps.max() > 1:
                raise ValueError(f"{key}: a sampled value is {int(steps.max())} bf16 steps from the reference")
            values, stepped = values + steps.numel(), stepped + int(steps.sum())
    if stepped > SAMPLE_SHARE * values:
        raise ValueError(f"{stepped} of {values} sampled values are a bf16 step away: not the same blend")
    return {"tensors": len(wmap), "values": values, "one_step_away": stepped}
