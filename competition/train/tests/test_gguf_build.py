"""gguf_build.py: the pinned llama.cpp fetch, the token comparison and the file hash (no llama.cpp, no model)."""

import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import gguf_build  # noqa: E402


class SetupCommands(unittest.TestCase):
    def test_fetches_the_pinned_commit_and_builds_both_tools(self) -> None:
        commands = gguf_build.setup_commands("/x/llama", jobs=4)
        fetch = next(c for c in commands if "fetch" in c)
        self.assertEqual(fetch[-1], gguf_build.LLAMA_COMMIT)
        self.assertTrue(gguf_build.LLAMA_COMMIT.startswith("34bb6567"))
        self.assertIn(["git", "-C", "/x/llama", "checkout", "-q", "FETCH_HEAD"], commands)
        build = commands[-1]
        self.assertEqual(build[build.index("-j") + 1], "4")
        self.assertEqual(build[build.index("--target") + 1 :], ["llama-quantize", "llama-server"])


class FirstDifference(unittest.TestCase):
    def test_equal(self) -> None:
        self.assertIsNone(gguf_build.first_difference([1, 2, 3], [1, 2, 3]))

    def test_differs_inside(self) -> None:
        self.assertEqual(gguf_build.first_difference([1, 2, 3], [1, 9, 3]), 1)

    def test_one_is_a_prefix(self) -> None:
        self.assertEqual(gguf_build.first_difference([1, 2], [1, 2, 3]), 2)
        self.assertEqual(gguf_build.first_difference([1, 1, 2], [1]), 1)


class Cpus(unittest.TestCase):
    def test_cgroup_quota_rounds_up(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "cpu.max")
            path.write_text("800000 100000\n")
            self.assertEqual(gguf_build.cpus(str(path)), 8)
            path.write_text("150000 100000\n")
            self.assertEqual(gguf_build.cpus(str(path)), 2)

    def test_no_quota_falls_back(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "cpu.max")
            path.write_text("max 100000\n")
            self.assertGreaterEqual(gguf_build.cpus(str(path)), 1)
            self.assertGreaterEqual(gguf_build.cpus(str(Path(folder, "absent"))), 1)


class Sha256(unittest.TestCase):
    def test_matches_hashlib(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "f.gguf")
            path.write_bytes(b"gguf" * 1000)
            self.assertEqual(gguf_build.sha256(path), hashlib.sha256(b"gguf" * 1000).hexdigest())


if __name__ == "__main__":
    unittest.main()
