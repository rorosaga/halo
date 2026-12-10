"""adapter_stack.py on tiny checkpoints, and hf_jobs.sh's SAVE=adapters lane run for real with `halo` and the hf CLI
replaced: the checkpoints stay adapters, and the model a reading job loads is the one the adapters were trained to."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import torch
from safetensors.torch import load_file, save_file

TRAIN = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(TRAIN), str(TRAIN.parent / "eval")]
import chain_core  # noqa: E402
from adapter_stack import DONE, STACK, mark, resolve, stack_of, write_stack  # noqa: E402

Q = "language_model.model.layers.0.self_attn.q_proj.weight"
LORA = "base_model.model.model.language_model.layers.0.self_attn.q_proj"
BF16 = torch.bfloat16


def make_base(folder: Path) -> None:
    folder.mkdir(parents=True)
    save_file({Q: torch.ones(2, 2, dtype=BF16)}, folder / "model.safetensors")
    (folder / "config.json").write_text("{}")
    (folder / DONE).write_text("x")


def make_adapter(folder: Path, a: list, b: list, trained_on: str) -> None:
    """An adapter of update 2 * B @ A."""
    folder.mkdir(parents=True)
    tensors = {"A": torch.tensor(a, dtype=BF16), "B": torch.tensor(b, dtype=BF16)}
    save_file({f"{LORA}.lora_{k}.weight": v for k, v in tensors.items()}, folder / "adapter_model.safetensors")
    cfg = {"r": 1, "lora_alpha": 2, "bias": "none", "base_model_name_or_path": trained_on}
    (folder / "adapter_config.json").write_text(json.dumps(cfg))


class StackTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        make_base(self.tmp / "s")
        make_adapter(self.tmp / "one", [[1.0, 2.0]], [[1.0], [0.5]], "/elsewhere/s")  # adds [[2, 4], [1, 2]]
        make_adapter(self.tmp / "two", [[0.0, 1.0]], [[1.0], [1.0]], "/elsewhere/one-merged")  # adds [[0, 2], [0, 2]]
        write_stack(
            self.tmp / "r", {"base": str(self.tmp / "s"), "adapters": [str(self.tmp / a) for a in ("one", "two")]}
        )

    def weights(self, model: Path) -> list:
        return load_file(Path(resolve(str(model), self.tmp / "local")) / "model.safetensors")[Q].tolist()

    def test_merges_the_adapters_in_order_on_the_base(self):
        self.assertEqual(self.weights(self.tmp / "r"), [[3.0, 7.0], [2.0, 5.0]])
        left = {p.name for p in (self.tmp / "local").iterdir()}
        self.assertEqual(len(left), 1, "the steps in between stay on the disk")

    def test_the_bf16_cast_falls_between_two_adapters(self):
        # 1 + 2^-8 + 2^-8: bf16 (8 bits of precision) rounds 1 + 2^-8 back to 1 each time; one cast would keep 1 + 2^-7
        for name, base in (("x", "s"), ("y", "x-merged")):
            make_adapter(self.tmp / name, [[2.0**-9, 0.0]], [[1.0], [0.0]], base)
        write_stack(self.tmp / "z", {"base": str(self.tmp / "s"), "adapters": [str(self.tmp / a) for a in "xy"]})
        self.assertEqual(self.weights(self.tmp / "z")[0][0], 1.0)

    def test_a_merged_folder_and_a_hub_id_are_loaded_as_they_are(self):
        self.assertEqual(resolve(str(self.tmp / "s")), str(self.tmp / "s"))
        self.assertEqual(resolve("org/model"), "org/model")

    def test_a_built_folder_is_reused_until_an_adapter_changes(self):
        first = resolve(str(self.tmp / "r"), self.tmp / "local")
        (Path(first) / "seen").touch()
        self.assertEqual(resolve(str(self.tmp / "r"), self.tmp / "local"), first)
        self.assertTrue((Path(first) / "seen").exists())
        shutil.rmtree(self.tmp / "two")
        make_adapter(self.tmp / "two", [[1.0, 1.0]], [[1.0], [1.0]], "/elsewhere/one-merged")
        self.assertEqual(self.weights(self.tmp / "r"), [[5.0, 7.0], [4.0, 5.0]])

    def test_refuses_an_unmarked_adapter_and_a_wrong_order(self):
        with self.assertRaisesRegex(ValueError, "without STACK.json"):
            resolve(str(self.tmp / "one"))
        for adapters in (["two"], ["two", "one"], ["one", "one"]):
            write_stack(
                self.tmp / "bad", {"base": str(self.tmp / "s"), "adapters": [str(self.tmp / a) for a in adapters]}
            )
            with self.assertRaisesRegex(ValueError, "wrong stack"):
                resolve(str(self.tmp / "bad"), self.tmp / "local")

    def test_mark_puts_each_checkpoint_on_top_of_the_start_models_stack(self):
        for step in (4, 10):
            make_adapter(self.tmp / f"g/checkpoint-{step}", [[1.0, 0.0]], [[1.0], [0.0]], "/tmp/stacks/r")
        with self.assertRaisesRegex(ValueError, "not 3 checkpoints"):
            mark(self.tmp / "g", str(self.tmp / "r"), 3)
        got = mark(self.tmp / "g", str(self.tmp / "r"), 2)
        self.assertEqual([p.name for p in got], ["checkpoint-4", "checkpoint-10"])
        self.assertEqual(
            stack_of(got[1]),
            {"base": str(self.tmp / "s"), "adapters": [str(self.tmp / "one"), str(self.tmp / "two"), str(got[1])]},
        )
        self.assertTrue((got[1] / DONE).is_file())
        self.assertEqual(self.weights(got[1]), [[5.0, 7.0], [2.0, 5.0]])

    def test_mark_writes_nothing_when_a_save_is_broken(self):
        for step in (4, 10):
            make_adapter(self.tmp / f"g/checkpoint-{step}", [[1.0, 0.0]], [[1.0], [0.0]], "/tmp/stacks/r")
        (self.tmp / "g/checkpoint-10/adapter_model.safetensors").write_bytes(b"")  # what a full bucket leaves
        with self.assertRaisesRegex(ValueError, "missing or empty"):
            mark(self.tmp / "g", str(self.tmp / "r"), 2)
        self.assertEqual(list((self.tmp / "g").rglob(STACK)), [])

    def test_the_readings_serve_the_merged_folder(self):
        old = chain_core.ADAPTER_STACK
        self.addCleanup(setattr, chain_core, "ADAPTER_STACK", old)
        stub = self.tmp / "stack.py"
        stub.write_text("import sys; print('noise'); print('/tmp/built/' + sys.argv[2].rsplit('/', 1)[1])")
        chain_core.ADAPTER_STACK = str(stub)
        self.assertEqual(chain_core.local_model(str(self.tmp / "r")), "/tmp/built/r")
        self.assertEqual(chain_core.local_model(str(self.tmp / "s")), str(self.tmp / "s"))
        self.assertEqual(chain_core.local_model("org/model"), "org/model")
        stub.write_text("raise SystemExit('wrong stack')")
        with self.assertRaisesRegex(RuntimeError, "wrong stack"):
            chain_core.local_model(str(self.tmp / "r"))


class LaneTest(unittest.TestCase):
    """hf_jobs.sh sft with the paths of the job moved into a temp folder, and the job's command run there."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.stub("uv", "exit 0")
        self.stub("uvx", 'for last; do :; done; printf "%s" "$last" > "$CMD"; echo "$*" >> "$CMD.args"')
        self.stub("nvidia-smi", "exit 0")

    def stub(self, name: str, body: str) -> None:
        (self.bin / name).write_text(f"#!/bin/bash\n{body}\n")
        (self.bin / name).chmod(0o755)

    def launch(self, lane: str, save: str | None) -> tuple[str, str]:
        cmd = self.tmp / "cmd"
        env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "HF_TOKEN": "x", "HF_NAMESPACE": "me", "CMD": str(cmd)}
        env |= {"SAVE": save} if save else {}
        argv = ["bash", "competition/train/hf_jobs.sh", lane, "sft-g-ministral3-8b-lora.yaml"]
        argv += ["1", "2"] if lane == "sft" else ["10"]
        subprocess.run(argv, cwd=TRAIN.parents[1], env=env, check=True, capture_output=True)
        return cmd.read_text(), cmd.with_name("cmd.args").read_text()

    def test_adapters_stay_adapters_and_carry_the_start_models_stack(self):
        halo, work, opt = self.tmp / "halo", self.tmp / "workspace", self.tmp / "opt"
        work.mkdir()
        opt.mkdir()
        (opt / "train").symlink_to(TRAIN)
        (opt / "configs").symlink_to(TRAIN / "configs")
        start = halo / "checkpoints/r2e2"
        make_base(halo / "checkpoints/s")
        make_adapter(halo / "checkpoints/one", [[1.0, 2.0]], [[1.0], [0.5]], "s")
        write_stack(start, {"base": str(halo / "checkpoints/s"), "adapters": [str(halo / "checkpoints/one")]})
        # the training: two adapters on the start model it was given
        self.stub(
            "halo",
            f'echo "$*" > {self.tmp}/halo.args\nfor n in 162 324; do d={halo}/checkpoints/sft-g/checkpoint-$n; '
            f"mkdir -p $d; cp {halo}/checkpoints/one/* $d/; "
            """sed -i.bak 's/"base_model_name_or_path": "s"/"base_model_name_or_path": "built"/' $d/adapter_config.json; done""",
        )
        self.stub("python3", f'exec "{sys.executable}" "$@"')
        command, _ = self.launch("sft", "adapters")
        command = command.replace("/opt/hc", str(opt)).replace("/workspace", str(work))
        # the config and the stacks' local disk name absolute paths of the job
        (opt / "configs").unlink()
        (opt / "configs").mkdir()
        text = (TRAIN / "configs/sft-g-ministral3-8b-lora.yaml").read_text().replace("/mnt/halo", str(halo))
        (opt / "configs/sft-g-ministral3-8b-lora.yaml").write_text(text)
        (opt / "train").unlink()
        shutil.copytree(TRAIN, opt / "train", ignore=shutil.ignore_patterns("tests", "__pycache__"))
        stack_py = opt / "train/adapter_stack.py"
        stack_py.write_text(stack_py.read_text().replace('"/tmp/stacks"', f'"{self.tmp}/stacks"'))
        env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": str(self.tmp)}
        proc = subprocess.run(["bash", "-c", command], env=env, capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        args = (self.tmp / "halo.args").read_text()
        self.assertIn(f"--model_name_or_path={self.tmp}/stacks/", args)
        for n in (162, 324):
            c = halo / f"checkpoints/sft-g/checkpoint-{n}"
            self.assertEqual(stack_of(c)["adapters"], [str(halo / "checkpoints/one"), str(c)])
            self.assertTrue((c / DONE).is_file())
        self.assertEqual(list(halo.rglob("*merged*")), [])

    def test_the_lanes_merge_by_default_and_never_with_save_adapters(self):
        for lane in ("sft", "smoke"):
            for save, merges in ((None, True), ("merged", True), ("adapters", False)):
                with self.subTest(lane=lane, save=save):
                    command, _ = self.launch(lane, save)
                    self.assertEqual("merge-peft-adapters" in command, merges)
                    self.assertEqual("adapter_stack.py mark" in command, not merges)

    def test_an_unknown_save_stops_the_launch(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.launch("sft", "adapter")


if __name__ == "__main__":
    unittest.main()
