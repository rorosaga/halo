"""hf_storage.py and the guard in hf_jobs.sh: private bytes are counted, and a full account submits nothing."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as Obj

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "competition/train"))
from hf_storage import GB, used_bytes, verdict  # noqa: E402


class FakeApi:
    def list_buckets(self, namespace):
        return [Obj(id="me/runs", private=True), Obj(id="me/open", private=False)]

    def list_bucket_tree(self, bucket_id, recursive):
        return [Obj(type="file", size=30 * GB), Obj(type="directory"), Obj(type="file", size=26 * GB)]

    def list_models(self, author):
        return [Obj(id="me/m", private=True), Obj(id="me/public", private=False)]

    def list_datasets(self, author):
        return []

    list_spaces = list_datasets

    def repo_info(self, repo_id, repo_type, files_metadata):
        return Obj(siblings=[Obj(size=2 * GB), Obj(size=None)])


class Storage(unittest.TestCase):
    def test_counts_private_buckets_and_repos_only(self):
        self.assertEqual(used_bytes(FakeApi(), "me"), 58 * GB)

    def test_verdict_states_the_numbers(self):
        ok, message = verdict(58 * GB, 100, 48)
        self.assertFalse(ok)
        for part in ("used 58.0 GB of 100", "free 42.0 GB", "needed 48 GB"):
            self.assertIn(part, message)
        self.assertTrue(verdict(52 * GB, 100, 48)[0])


class Guard(unittest.TestCase):
    """hf_jobs.sh with `uv` (the check) and `uvx` (the hf CLI) replaced by stubs that log their arguments."""

    def run_lane(self, check_exit, *args):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp, "calls")
            for name, code in (("uv", check_exit), ("uvx", 0)):
                stub = Path(tmp, name)
                stub.write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\nexit {code}\n')
                stub.chmod(0o755)
            data = Path(tmp, "data")
            data.mkdir()
            (data / "dataset_dict.json").write_text("{}")
            env = {"PATH": f"{tmp}:{os.environ['PATH']}", "HF_TOKEN": "x", "HF_NAMESPACE": "me", "MAX_TOKENS": "8"}
            args = [str(data) if a == "DATA" else a for a in args]
            cmd = ["bash", "competition/train/hf_jobs.sh", *args]
            result = subprocess.run(cmd, cwd=REPO, env=env, capture_output=True, text=True, check=False)
            return result.returncode, log.read_text().splitlines()

    LANES = (
        (("data", "DATA"), "100 1 1"),
        (("smoke", "sft-locomo4-ministral3-8b-lora.yaml", "5"), "100 24 1"),
        (("sft", "sft-locomo4-ministral3-8b-lora.yaml", "2", "4"), "100 24 2"),
        (("grpo", "grpo-offline-smoke-ministral3-8b-lora.yaml", "1", "--dry-run"), "100 1 2"),
        (("sample", "checkpoints/m", "prompts.jsonl", "1", "5"), "100 1 1"),
    )

    def test_full_storage_stops_every_lane_before_the_hf_cli(self):
        for args, figures in self.LANES:
            with self.subTest(lane=args[0]):
                code, calls = self.run_lane(1, *args)
                self.assertNotEqual(code, 0)
                self.assertEqual(len(calls), 1, calls)
                self.assertTrue(calls[0].startswith("uv run"), calls)
                self.assertTrue(calls[0].endswith(f"me {figures}"), calls)

    def test_room_enough_goes_on_to_the_hf_cli(self):
        for args, _ in self.LANES:
            with self.subTest(lane=args[0]):
                code, calls = self.run_lane(0, *args)
                self.assertEqual(code, 0, calls)
                self.assertTrue(any(c.startswith("uvx ") for c in calls[1:]), calls)

    def test_only_the_sft_lanes_merge_in_the_job(self):
        merges = {"sft": True, "smoke": True, "grpo": False}
        for args, _ in self.LANES:
            if args[0] in merges:
                with self.subTest(lane=args[0]):
                    _, calls = self.run_lane(0, *args)
                    self.assertEqual("merge-peft-adapters" in "\n".join(calls), merges[args[0]])


if __name__ == "__main__":
    unittest.main()
