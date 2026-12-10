"""interp.py: W(0) is REC, W(1) is CAND, W(0.5) the midpoint; W(a, b) = S + a(R1 - S) + b(R2 - S) has exact ends and
matches hand-computed values; the same point built from S and two LoRA adapters (S + a D1 + b D2) likewise; mismatched
checkpoints or adapters are refused and nothing is written."""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import torch
from safetensors.torch import load_file, save_file

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from interp import (  # noqa: E402
    combine,
    combine_folders,
    interpolate,
    interpolate_streamed,
    lora_blend_folders,
    lora_target,
    save_sample,
    tensor_shas,
    verify_sample,
)


def make(folder: Path, seed: int, extra: dict | None = None, shape=(4, 8)) -> None:
    g = torch.Generator().manual_seed(seed)
    folder.mkdir(parents=True)
    a = {"w1": torch.randn(*shape, generator=g).to(torch.bfloat16), "ids": torch.arange(3)}
    b = {"w2": torch.randn(5, generator=g).to(torch.bfloat16), **(extra or {})}
    save_file(a, folder / "model-00001-of-00002.safetensors")
    save_file(b, folder / "model-00002-of-00002.safetensors")
    wm = {k: "model-00001-of-00002.safetensors" for k in a} | {k: "model-00002-of-00002.safetensors" for k in b}
    (folder / "model.safetensors.index.json").write_text(json.dumps({"weight_map": wm}))
    (folder / "config.json").write_text(f'{{"seed": {seed}}}')


def load(folder: Path) -> dict:
    out = {}
    for f in sorted(folder.glob("*.safetensors")):
        out |= load_file(f)
    return out


class InterpTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        make(self.tmp / "rec", 1)
        make(self.tmp / "cand", 2)
        self.rec, self.cand = load(self.tmp / "rec"), load(self.tmp / "cand")

    def test_ends_are_exact(self):
        interpolate(self.tmp / "rec", self.tmp / "cand", self.tmp / "a0", 0.0)
        interpolate(self.tmp / "rec", self.tmp / "cand", self.tmp / "a1", 1.0)
        for k, v in self.rec.items():
            self.assertTrue(torch.equal(load(self.tmp / "a0")[k], v))
        for k, v in self.cand.items():
            self.assertTrue(torch.equal(load(self.tmp / "a1")[k], v))
        self.assertEqual((self.tmp / "a0" / "config.json").read_text(), '{"seed": 1}')  # REC's config

    def test_midpoint(self):
        interpolate(self.tmp / "rec", self.tmp / "cand", self.tmp / "half", 0.5)
        got = load(self.tmp / "half")
        for k in ("w1", "w2"):
            want = ((self.rec[k].float() + self.cand[k].float()) / 2).to(torch.bfloat16)
            self.assertEqual(got[k].dtype, torch.bfloat16)
            self.assertTrue(torch.equal(got[k], want))
        self.assertTrue(torch.equal(got["ids"], self.rec["ids"]))

    def test_streamed_writes_the_same_files(self):
        for a in (0.0, 0.3, 1.0):
            whole, streamed = self.tmp / f"whole-{a}", self.tmp / f"streamed-{a}"
            interpolate(self.tmp / "rec", self.tmp / "cand", whole, a)
            shas = interpolate_streamed(self.tmp / "rec", self.tmp / "cand", streamed, a)
            self.assertEqual(shas, tensor_shas(whole))
            self.assertEqual({p.name for p in whole.iterdir()}, {p.name for p in streamed.iterdir()})
            got = load(streamed)
            for k, v in load(whole).items():
                self.assertTrue(torch.equal(got[k], v))

    def test_sample_accepts_a_rounding_step_and_refuses_another_point(self):
        big = {"w": torch.randn(100, 50, generator=torch.Generator().manual_seed(5)).to(torch.bfloat16)}
        for name, seed in (("r", 1), ("c", 2)):
            make(self.tmp / name, seed)
            save_file(
                {k: v + seed * 0.01 for k, v in big.items()}, self.tmp / name / "model-00003-of-00003.safetensors"
            )
            index = self.tmp / name / "model.safetensors.index.json"
            wmap = json.loads(index.read_text())["weight_map"] | {"w": "model-00003-of-00003.safetensors"}
            index.write_text(json.dumps({"weight_map": wmap}))
        here, shard = self.tmp / "here", "model-00003-of-00003.safetensors"
        interpolate_streamed(self.tmp / "r", self.tmp / "c", here, 0.55)
        save_sample(here, self.tmp / "sample.safetensors")
        self.assertEqual(verify_sample(here, self.tmp / "sample.safetensors")["one_step_away"], 0)
        built = load_file(here / shard)["w"]

        def rebuilt(steps: int, count: int) -> None:
            bits = built.view(torch.int16).clone()
            bits.reshape(-1)[:count] += steps
            save_file({"w": bits.view(torch.bfloat16)}, here / shard)

        rebuilt(steps=1, count=2)  # two values another processor rounded to the neighbour
        self.assertEqual(verify_sample(here, self.tmp / "sample.safetensors")["one_step_away"], 2)
        for steps, count in ((2, 1), (1, 200)):
            rebuilt(steps, count)
            with self.assertRaisesRegex(ValueError, "bf16 step"):
                verify_sample(here, self.tmp / "sample.safetensors")
        near = self.tmp / "near"  # the same ends at a = 0.54
        interpolate_streamed(self.tmp / "r", self.tmp / "c", near, 0.54)
        with self.assertRaisesRegex(ValueError, "bf16 step"):
            verify_sample(near, self.tmp / "sample.safetensors")

    def test_refuses_a_folder_that_holds_files(self):
        for write in (interpolate, interpolate_streamed):
            out = self.tmp / write.__name__
            out.mkdir()
            (out / "model-00009-of-00009.safetensors").write_bytes(b"another point")
            with self.assertRaises(FileExistsError):
                write(self.tmp / "rec", self.tmp / "cand", out, 0.5)
            self.assertEqual([p.name for p in out.iterdir()], ["model-00009-of-00009.safetensors"])

    def test_leaves_mount_leftovers_behind(self):
        for name in ("model-00001-of-00002.safetensors.tmp.12", ".tmp_config.json", "DONE"):
            (self.tmp / "rec" / name).write_text("leftover")
        for write in (interpolate, interpolate_streamed):
            out = self.tmp / write.__name__
            write(self.tmp / "rec", self.tmp / "cand", out, 0.5)
            self.assertEqual({p.name for p in out.iterdir()}, {p.name for p in (self.tmp / "cand").iterdir()})

    def test_refuses_an_index_that_is_not_the_shards(self):
        index = self.tmp / "cand" / "model.safetensors.index.json"
        shard = self.tmp / "cand" / "model-00002-of-00002.safetensors"
        save_file({**load_file(shard), "stray": torch.zeros(2)}, shard)  # in a shard, in neither index
        with self.assertRaisesRegex(ValueError, "stray"):
            interpolate(self.tmp / "rec", self.tmp / "cand", self.tmp / "out", 0.5)
        self.assertNotIn("stray", index.read_text())
        self.assertFalse((self.tmp / "out").exists())

    def test_refuses_mismatch(self):
        make(self.tmp / "extra", 3, extra={"w3": torch.zeros(2).to(torch.bfloat16)})
        make(self.tmp / "shape", 3, shape=(4, 9))
        for bad in ("extra", "shape"):
            with self.assertRaises(ValueError):
                interpolate(self.tmp / "rec", self.tmp / bad, self.tmp / f"out-{bad}", 0.5)
            self.assertFalse((self.tmp / f"out-{bad}").exists())


class CombineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        for name, seed in (("s", 1), ("r1", 2), ("r2", 3)):
            make(self.tmp / name, seed)
        self.s, self.r1, self.r2 = (load(self.tmp / n) for n in ("s", "r1", "r2"))

    def run_point(self, a: float, b: float, r2: str = "r2") -> Path:
        out = self.tmp / f"w-{a}-{b}-{r2}"
        combine_folders(self.tmp / "s", self.tmp / "r1", self.tmp / r2, out, a, b)
        return out

    def test_ends_are_exact(self):
        for (a, b), want in (((0.0, 0.0), self.s), ((1.0, 0.0), self.r1), ((0.0, 1.0), self.r2)):
            out = self.run_point(a, b)
            got = load(out)
            self.assertEqual(set(got), set(want))
            for k, v in want.items():
                self.assertTrue(torch.equal(got[k], v), f"W({a}, {b}) {k}")
            self.assertEqual((out / "config.json").read_text(), '{"seed": 1}')  # S's config, whatever the point

    def test_hand_computed(self):
        # Values exact in bf16. W(0.5, 1.5) = S + 0.5 (R1 - S) + 1.5 (R2 - S):
        #   1 + 0.5 (3 - 1) + 1.5 (2 - 1) = 3.5;  2 + 0.5 (0 - 2) + 1.5 (4 - 2) = 4;  -1 + 0.5 (1 + 1) + 1.5 (-1 + 1) = 0
        bf = torch.bfloat16
        s, r1, r2 = (torch.tensor(v, dtype=bf) for v in ([1.0, 2.0, -1.0], [3.0, 0.0, 1.0], [2.0, 4.0, -1.0]))
        got = combine(s, r1, r2, 0.5, 1.5)
        self.assertEqual(got.dtype, bf)
        self.assertEqual(got.tolist(), [3.5, 4.0, 0.0])
        # Swapped: 1 + 1.5 (2) + 0.5 (1) = 4.5;  2 + 1.5 (-2) + 0.5 (2) = 0;  -1 + 1.5 (2) + 0.5 (0) = 2
        self.assertEqual(combine(s, r1, r2, 1.5, 0.5).tolist(), [4.5, 0.0, 2.0])
        # Integer tensors (ids, positions) are S's, never blended.
        ids = torch.arange(3)
        self.assertTrue(torch.equal(combine(ids, ids + 1, ids + 2, 0.5, 1.5), ids))

    def test_folder_point_is_float32_cast_once(self):
        out = self.run_point(0.2, 1.5)
        got = load(out)
        for k in ("w1", "w2"):
            s, r1, r2 = self.s[k].float(), self.r1[k].float(), self.r2[k].float()
            want = (s + 0.2 * (r1 - s) + 1.5 * (r2 - s)).to(torch.bfloat16)
            self.assertEqual(got[k].dtype, torch.bfloat16)
            self.assertTrue(torch.equal(got[k], want), k)
        self.assertTrue(torch.equal(got["ids"], self.s["ids"]))
        self.assertEqual(
            sorted(p.name for p in out.glob("*.safetensors")),
            sorted(p.name for p in (self.tmp / "s").glob("*.safetensors")),
        )

    def test_refuses_mismatch(self):
        make(self.tmp / "extra", 4, extra={"w3": torch.zeros(2).to(torch.bfloat16)})
        make(self.tmp / "shape", 4, shape=(4, 9))
        for bad in ("extra", "shape"):
            for r1, r2 in ((bad, "r2"), ("r1", bad)):
                out = self.tmp / f"out-{r1}-{r2}"
                with self.assertRaises(ValueError):
                    combine_folders(self.tmp / "s", self.tmp / r1, self.tmp / r2, out, 0.2, 1.5)
                self.assertFalse(out.exists())
        with self.assertRaises(ValueError):
            combine_folders(self.tmp / "s", self.tmp / "r1", self.tmp / "r2", self.tmp / "nan", 0.2, float("nan"))
        self.assertFalse((self.tmp / "nan").exists())


Q = "language_model.model.layers.0.self_attn.q_proj.weight"  # S's names (the merged folders' layout)
NORM = "language_model.model.layers.0.input_layernorm.weight"
LORA = "base_model.model.model.language_model.layers.0.self_attn.q_proj"  # PEFT's names for the same weight


def make_s(folder: Path) -> None:
    folder.mkdir(parents=True)
    bf = torch.bfloat16
    save_file({Q: torch.ones(2, 2, dtype=bf), NORM: torch.tensor([3.0, -1.0], dtype=bf)}, folder / "model.safetensors")
    (folder / "config.json").write_text('{"s": true}')


def make_adapter(folder: Path, a: list, b: list, r: int = 1, alpha: int = 2, **cfg) -> None:
    folder.mkdir(parents=True)
    bf = torch.bfloat16
    tensors = {f"{LORA}.lora_A.weight": torch.tensor(a, dtype=bf), f"{LORA}.lora_B.weight": torch.tensor(b, dtype=bf)}
    save_file(tensors, folder / "adapter_model.safetensors")
    cfg = {"r": r, "lora_alpha": alpha, "bias": "none", "base_model_name_or_path": "/mnt/checkpoints/s", **cfg}
    (folder / "adapter_config.json").write_text(json.dumps(cfg))


class LoraBlendTest(unittest.TestCase):
    # alpha / r = 2.  D1 = 2 [[1], [0.5]] @ [[1, 2]] = [[2, 4], [1, 2]];  D2 = 2 [[1], [1]] @ [[0, 1]] = [[0, 2], [0, 2]]
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        make_s(self.tmp / "s")
        make_adapter(self.tmp / "a1", [[1.0, 2.0]], [[1.0], [0.5]])
        make_adapter(self.tmp / "a2", [[0.0, 1.0]], [[1.0], [1.0]])
        self.s = load(self.tmp / "s")

    def point(self, a: float, b: float, a2: str = "a2") -> dict:
        out = self.tmp / f"w-{a}-{b}-{a2}"
        lora_blend_folders(self.tmp / "s", [(self.tmp / "a1", a), (self.tmp / a2, b)], out)
        self.assertEqual((out / "config.json").read_text(), '{"s": true}')
        return load(out)

    def test_zero_is_s(self):
        got = self.point(0.0, 0.0)
        for k, v in self.s.items():
            self.assertTrue(torch.equal(got[k], v), k)

    def test_hand_computed(self):
        # W(0.5, 1.5) = 1 + 0.5 D1 + 1.5 D2 = [[1 + 1 + 0, 1 + 2 + 3], [1 + 0.5 + 0, 1 + 1 + 3]]
        got = self.point(0.5, 1.5)
        self.assertEqual(got[Q].dtype, torch.bfloat16)
        self.assertEqual(got[Q].tolist(), [[2.0, 6.0], [1.5, 5.0]])
        self.assertEqual(self.point(1.0, 0.0)[Q].tolist(), [[3.0, 5.0], [2.0, 3.0]])  # S + D1
        self.assertEqual(self.point(0.0, 1.0)[Q].tolist(), [[1.0, 3.0], [1.0, 3.0]])  # S + D2
        self.assertTrue(torch.equal(got[NORM], self.s[NORM]))  # a weight no adapter touches is S's

    def test_refuses_an_adapter_trained_on_another_checkpoint(self):
        # F's case: its adapter sits on E1 = S + D1, so S + c * D_F is not a point between S and F
        make_adapter(self.tmp / "on-e1", [[0.0, 1.0]], [[1.0], [1.0]], base_model_name_or_path="/mnt/checkpoints/e1")
        make_adapter(self.tmp / "unnamed", [[0.0, 1.0]], [[1.0], [1.0]], base_model_name_or_path=None)
        for bad in ("on-e1", "unnamed"):
            with self.assertRaisesRegex(ValueError, "blend the merged folders"):
                lora_blend_folders(self.tmp / "s", [(self.tmp / bad, 0.4)], self.tmp / f"w-{bad}")
            self.assertFalse((self.tmp / f"w-{bad}").exists())
        # S under another local name is still S
        (self.tmp / "s").rename(self.tmp / "local")
        lora_blend_folders(self.tmp / "local", [(self.tmp / "a1", 1.0)], self.tmp / "named", s_name="s")
        self.assertEqual(load(self.tmp / "named")[Q].tolist(), [[3.0, 5.0], [2.0, 3.0]])

    def test_peft_names_map_to_s(self):
        real = "base_model.model.model.language_model.layers.33.mlp.down_proj.lora_B.weight"
        self.assertEqual(lora_target(real), ("language_model.model.layers.33.mlp.down_proj.weight", "B"))
        with self.assertRaises(ValueError):
            lora_target("base_model.model.model.language_model.layers.0.mlp.down_proj.weight")

    def test_refuses_bad_adapters(self):
        make_adapter(self.tmp / "shape", [[1.0, 2.0, 3.0]], [[1.0], [1.0]])  # makes 2 x 3, S has 2 x 2
        make_adapter(self.tmp / "rslora", [[0.0, 1.0]], [[1.0], [1.0]], use_rslora=True)
        make_adapter(self.tmp / "rank", [[0.0, 1.0]], [[1.0], [1.0]], r=2)
        (self.tmp / "other").mkdir()
        save_file(
            {
                k.replace("q_proj", "k_proj"): v
                for k, v in load_file(self.tmp / "a2" / "adapter_model.safetensors").items()
            },
            self.tmp / "other" / "adapter_model.safetensors",
        )
        shutil.copy(self.tmp / "a2" / "adapter_config.json", self.tmp / "other" / "adapter_config.json")
        for bad in ("shape", "rslora", "rank", "other"):
            out = self.tmp / f"w-bad-{bad}"
            with self.assertRaises(ValueError, msg=bad):
                lora_blend_folders(self.tmp / "s", [(self.tmp / "a1", 0.2), (self.tmp / bad, 1.5)], out)
            self.assertFalse(out.exists(), bad)
        with self.assertRaises(ValueError):
            lora_blend_folders(self.tmp / "s", [(self.tmp / "a1", float("inf"))], self.tmp / "inf")
        self.assertFalse((self.tmp / "inf").exists())


if __name__ == "__main__":
    unittest.main()
