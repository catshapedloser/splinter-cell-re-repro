"""Generated interval and evidence controls for the offline join."""

import unittest

from analyze_ios_pipeline_windows import METRICS, analyze


KEY = "ab" * 32


def sample(timestamp, index, event, *, window=1, generation=1, path="display_link"):
    identity = f"path={path} event={event} generation={generation} window={window}"
    yield (f"[ 0.012] [info] [t0001] promotion resources: {identity} sample={index} ticks={index} "
           f"host_seconds={timestamp} platform=simulator footprint_ok=1 footprint_bytes=512 resident_ok=1 "
           f"resident_bytes=1024 footprint_samples={index} sampled_peak_footprint_bytes=512 "
           "thermal=nominal sampled_peak_thermal=nominal thermal_changes=0 low_power=0 low_power_changes=0 "
           "headroom_status=unavailable headroom_bytes=0")
    if index > 1:
        for metric in sorted(METRICS):
            yield (f"[ 0.012] promotion budget: {identity} resource_sample={index} metric={metric} "
                   "samples=0 over_120=0 overflow=0 p50_upper_ms=-1 p95_upper_ms=-1 p99_upper_ms=-1 max_ms=-1")


def windows():
    return "\n".join((*sample(10, 1, "begin"), *sample(11, 2, "sample"), *sample(12, 3, "inactive"),
                      *sample(13, 1, "begin", window=2, generation=0, path="sdl_fallback"),
                      *sample(14, 2, "stopped", window=2, generation=0, path="sdl_fallback")))


def miss(begin, end, *, epoch=1, ordinal=1, total=10000, built=1):
    return (f"[ 3.414] metal pipeline interval: epoch={epoch} ordinal={ordinal} key={KEY} begin={begin} end={end} "
            f"built={built} hits=1 stage_hits=0 translation_ns=4000 functions_ns=2000 pipeline_ns=3000 total_ns={total}")


def epoch(*, serial=1, hits=1, misses=1, retained=1, dropped=0):
    return (f"[ 3.415] metal pipeline epoch: epoch={serial} hits={hits} misses={misses} "
            f"retained={retained} dropped={dropped}")


class CorrelationTests(unittest.TestCase):
    def correlate(self, *trace):
        return analyze("\n".join((windows(), *trace)))

    def test_starts_on_cutpoint_and_only_touches_next_slice(self):
        row, = self.correlate(miss(11, 12), epoch())["misses"]
        self.assertEqual(row["relation"], "contained")
        self.assertEqual([(span["from_sample"], span["to_sample"], span["overlap_ms"])
                          for span in row["overlap"]], [(2, 3, 1000)])

    def test_splits_at_sample_without_double_counting(self):
        row, = self.correlate(miss(10.75, 11.125), epoch())["misses"]
        self.assertEqual(row["relation"], "crosses_sample")
        self.assertEqual([span["overlap_ms"] for span in row["overlap"]], [250, 125])

    def test_splits_across_lifecycle_windows_without_counting_gap(self):
        row, = self.correlate(miss(11.75, 13.125), epoch())["misses"]
        self.assertEqual(row["relation"], "crosses_window")
        self.assertEqual([(span["path"], span["overlap_ms"]) for span in row["overlap"]],
                         [("display_link", 250), ("sdl_fallback", 125)])

    def test_classifies_unobserved_start_gap_and_exit(self):
        a = miss(9, 10, ordinal=1)
        b = miss(12, 13, ordinal=2)
        c = miss(14, 15, ordinal=3)
        d = epoch(hits=3, misses=3, retained=3)
        self.assertEqual([r["relation"] for r in self.correlate(a, b, c, d)["misses"]],
                         ["before_first_window", "between_windows", "after_last_window"])

    def test_trace_retirement_order_is_independent_of_window_time(self):
        a, b = miss(13.25, 13.5, epoch=2), epoch(serial=2)
        c, d = miss(10.25, 10.5), epoch()
        verdict = analyze("\n".join((a, b, windows(), c, d)))
        self.assertEqual([row["epoch"] for row in verdict["pipeline_epochs"]], [1, 2])
        self.assertEqual([r["overlap"][0]["window"] for r in verdict["misses"]], [2, 1])

    def test_lost_rows_are_allowed_only_when_accounted_for_at_capacity(self):
        rows = [miss(20 + i, 20.5 + i, ordinal=i + 1) for i in range(128)]
        r = self.correlate(*rows, epoch(hits=128, misses=130, retained=128, dropped=2))
        self.assertEqual(r["dropped_misses"], 2)
        with self.assertRaises(ValueError):
            self.correlate(*rows[:-1], epoch(hits=128, misses=130, retained=128, dropped=2))

    def test_build_failure_and_budget_are_reported_independently(self):
        row, = self.correlate(miss(10.25, 10.5, total=9_000_000, built=0), epoch())["misses"]
        self.assertFalse(row["built"])
        self.assertTrue(row["cpu_build_over_120_budget"])

    def test_refuses_missing_duplicate_and_impossible_trace_records(self):
        valid = miss(10.25, 10.5)
        for report in ((valid,), (epoch(),), (valid, epoch(), epoch()), (valid, valid, epoch()),
                       (miss("NaN", 13), epoch()), (miss(12, 11), epoch()),
                       (miss(11, 11.001, total=2_000_000), epoch()),
                       (miss(11, 12, total=999), epoch())):
            with self.subTest(report=report), self.assertRaises(ValueError):
                self.correlate(*report)

    def test_default_off_requires_empty_trace(self):
        self.assertEqual(analyze(windows(), expect_trace=False)["misses"], [])
        with self.assertRaises(ValueError):
            analyze(windows())
        with self.assertRaises(ValueError):
            analyze(windows() + "\n" + epoch(hits=0, misses=0, retained=0), expect_trace=False)

    def test_refuses_unpaired_mixed_and_repeated_timing_rows(self):
        valid = windows()
        row = next(line for line in valid.splitlines() if "promotion budget:" in line)
        alternatives = (valid.replace(row, "", 1), valid.replace(row, row.replace("generation=1", "generation=2")),
                        valid.replace(row, row.replace("resource_sample=2", "resource_sample=1")),
                        valid + "\n" + row, valid.replace("host_seconds=14 ", "host_seconds=13 ", 1),
                        valid.replace("event=inactive", "event=sample"), valid.replace("host_seconds=13 ", "host_seconds=11.5 "))
        for report in alternatives:
            with self.subTest(report=report[-350:]), self.assertRaises(ValueError):
                analyze(report, expect_trace=False)


if __name__ == "__main__":
    unittest.main()
