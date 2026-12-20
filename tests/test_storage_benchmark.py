"""Keep the offline measurement fixtures honest without gating on wall time."""
import asyncio
import unittest

from scripts import benchmark_storage as bench
from tests.helpers import Files


class StorageBenchmark(Files, unittest.TestCase):
    def setUp(self):
        self.files()
        (self.root / "workspace").mkdir()
        (self.root / "other").mkdir()

    def test_query_and_stream_counters(self):
        report = asyncio.run(bench.tasks(self.root, 51))
        self.assertEqual(report["poll"]["snapshots"], 50)
        self.assertLessEqual(report["poll"]["selects"], 4)
        self.assertEqual(report["admission"]["task_decodes"], 0)
        for key in ("model", "effort", "omitted"):
            stats = report["preflight"][key]
            self.assertEqual((stats["selects"], stats["task_decodes"]), (int(key != "omitted"), 0))
        pages = bench.artifacts(self.root)
        for name, budget in (("ascii", 65536), ("tiny", 32768)):
            info = pages[name]
            self.assertGreaterEqual(info["first_bytes"], info["size_bytes"])
            self.assertLessEqual(info["subsequent_bytes"], (info["pages"] - 1) * budget)
        self.assertTrue(pages["utf8"]["reassembled"] and pages["binary"]["reassembled"])

    def test_crash_before_checkpoint_and_after_one_committed_suffix(self):
        for count in (15, 17):
            with self.subTest(chunks=count):
                full = bench.journal(self.root, count, False)
                parts = bench.journal(self.root, count, True)
                self.assertEqual(full["final_message_bytes"], 16384 * count * (count + 1) // 2)
                self.assertEqual(parts["append_bytes"], 16384 * count)
                self.assertEqual(parts["checkpoint_bytes"], 16384 * 16 * (count // 16))
                for report in (full, parts):
                    self.assertEqual(report["recovered_bytes"], 16384 * count)
                    self.assertEqual(report["recovered_events"], count)
