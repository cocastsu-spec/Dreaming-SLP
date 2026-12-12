from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.benchmark_local_kernel import benchmark, summarize


class LocalKernelBenchmarkTests(unittest.TestCase):
    def test_percentiles_need_enough_samples_and_use_nearest_rank_for_tail(self):
        self.assertIsNone(summarize([1_000_000] * 19)["p95"])
        sizes = [n * 1_000_000 for n in range(21, 0, -1)]
        self.assertEqual(summarize(sizes), {
            "samples": 21, "unit": "ms", "min": 1.0, "p50": 11.0, "p95": 20.0, "max": 21.0,
        })

    def test_small_benchmark_runs_real_transactions_and_cold_bridge(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            receipt = benchmark(root, 2)
            self.assertEqual(receipt["classification"], "LOCAL_KERNEL_BENCHMARK_ONLY")
            self.assertEqual(receipt["assignedPeers"], 20)
            self.assertEqual([receipt[key] for key in ("ui", "provider", "performanceAcceptance")],
                             ["NOT_RUN"] * 3)
            self.assertNotIn(str(root), repr(receipt))
            self.assertEqual(set(receipt["measurements"]), {"appendOneEvent", "readEventPage", "coldBridgeSnapshot"})
            for value in receipt["measurements"].values():
                self.assertEqual(value["samples"], 2)
                self.assertLessEqual(value["min"], value["p50"])
                self.assertLessEqual(value["p50"], value["max"])
                self.assertIsNone(value["p95"])
            with self.assertRaises(ValueError):
                benchmark(root, 2)
