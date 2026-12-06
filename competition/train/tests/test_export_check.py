"""export_check.py: a merged folder passes only with every shard of its index and the base's tokenizer."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "export_check.py"
sys.path.insert(0, str(SCRIPT.parent))
from export_check import BASE_TOKENIZER_FILES  # noqa: E402

SHARDS = ("model-00001-of-00002.safetensors", "model-00002-of-00002.safetensors")
INDEX = "model.safetensors.index.json"


class ExportCheck(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base, self.merged = Path(tmp.name, "base"), Path(tmp.name, "merged")
        for folder in (self.base, self.merged):
            folder.mkdir()
            for name in BASE_TOKENIZER_FILES:
                (folder / name).write_text(name)
        for shard in SHARDS:
            (self.merged / shard).write_text("weights")
        (self.merged / INDEX).write_text(json.dumps({"weight_map": {"a": SHARDS[0], "b": SHARDS[1]}}))

    def check(self):
        cmd = [sys.executable, str(SCRIPT), str(self.merged), str(self.base)]
        return subprocess.run(cmd, capture_output=True, text=True, check=False)

    def assert_fails(self, words):
        result = self.check()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn(words, result.stderr)

    def test_whole_folder_passes(self):
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_missing_shard_fails(self):
        (self.merged / SHARDS[1]).unlink()
        self.assert_fails(f"{SHARDS[1]} is named by the index and missing")

    def test_no_index_and_no_weights_fails(self):
        for name in (*SHARDS, INDEX):
            (self.merged / name).unlink()
        self.assert_fails("no weights")

    def test_single_file_model_passes(self):
        for name in (*SHARDS, INDEX):
            (self.merged / name).unlink()
        (self.merged / "model.safetensors").write_text("weights")
        self.assertEqual(self.check().returncode, 0)

    def test_temp_file_beside_whole_shards_only_warns(self):
        (self.merged / ".tmpAbC123").write_text("partial")
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("WARNING merged: .tmpAbC123 is a leftover temp file", result.stderr)

    def test_temp_file_does_not_stand_in_for_a_shard(self):
        (self.merged / SHARDS[0]).rename(self.merged / ".tmpAbC123")
        self.assert_fails(f"{SHARDS[0]} is named by the index and missing")

    def test_changed_tokenizer_file_still_fails(self):
        (self.merged / "processor_config.json").write_text("other")
        self.assert_fails("processor_config.json differs")


if __name__ == "__main__":
    unittest.main()
