"""interp.py: W(0) is REC, W(1) is CAND, W(0.5) the midpoint, mismatched checkpoints are refused."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

import torch
from safetensors.torch import load_file, save_file

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from interp import interpolate  # noqa: E402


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

    def test_refuses_mismatch(self):
        make(self.tmp / "extra", 3, extra={"w3": torch.zeros(2).to(torch.bfloat16)})
        make(self.tmp / "shape", 3, shape=(4, 9))
        for bad in ("extra", "shape"):
            with self.assertRaises(ValueError):
                interpolate(self.tmp / "rec", self.tmp / bad, self.tmp / f"out-{bad}", 0.5)
            self.assertFalse((self.tmp / f"out-{bad}").exists())


if __name__ == "__main__":
    unittest.main()
