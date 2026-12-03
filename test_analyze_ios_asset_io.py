"""Generated controls for asset locality, read outcomes and trace coverage."""

import unittest

from analyze_ios_asset_io import OPERATIONS, analyze_asset_io, asset_identity
from test_analyze_ios_pipeline_windows import windows


def trace(*, begin=10.25, end=10.5, requested=8, completed=4, result="short"):
    yield (f"[ 4.106] asset io interval: epoch=1 seq=1 op=read root=media asset={asset_identity('Media/cue.bin')} "
           f"begin={begin} end={end} offset=200 requested={requested} completed={completed} result={result}")
    for op in OPERATIONS:
        suffix = (f"count=1 requested={requested} completed={completed} "
                  f"over_120={int(end - begin > 1 / 120)} max_ns={round((end - begin) * 1e9)}"
                  if op == "read" else "count=0 requested=0 completed=0 over_120=0 max_ns=0")
        yield f"[ 4.106] asset io totals: epoch=1 op={op} {suffix}"
    yield "[ 4.106] asset io epoch: epoch=1 seen=1 retained=1 omitted=0 invalid_clock=0"


class AssetLogTests(unittest.TestCase):
    def analyze_log(self, *rows):
        return analyze_asset_io("\n".join((windows(), *rows)))["epochs"]

    def test_canonical_asset_id_follows_guest_case_and_root(self):
        self.assertEqual(asset_identity("Default/payload.bin"), "e05c6a48e0c9f3fd")
        self.assertEqual(asset_identity("d:\\DEFAULT\\.\\payload.bin"), "e05c6a48e0c9f3fd")
        for path in ("E:/default/payload.bin", "Default/../outside.bin", "/Users/a/game/Media/cue.bin"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                asset_identity(path)

    def test_guest_read_results_checked_against_bytes(self):
        for result, done in (("short", 4), ("ok", 8), ("empty", 0), ("failed", 0)):
            epoch, = self.analyze_log(*trace(completed=done, result=result))
            row, = epoch["intervals"]
            self.assertEqual((row["wall_ms"], row["relation"], row["completed"]), (250, "contained", done))
        for result, done in (("short", 8), ("ok", 4), ("empty", 4), ("failed", 1), ("short", 9)):
            with self.subTest(result=result, done=done), self.assertRaises(ValueError):
                self.analyze_log(*trace(completed=done, result=result))

    def test_crosses_startup_and_active_cutpoints_without_inflating_overlap(self):
        epoch, = self.analyze_log(*trace(begin=9.75, end=11.25))
        row, = epoch["intervals"]
        self.assertEqual(row["relation"], "crosses_window")
        self.assertEqual([item["overlap_ms"] for item in row["overlap"]], [1000, 250])
        self.assertTrue(row["wall_over_120_budget"])

    def test_clock_resolution_reports_unlocated_zero_length_interval(self):
        epoch, = self.analyze_log(*trace(begin=10.25, end=10.25))
        row, = epoch["intervals"]
        self.assertEqual((row["relation"], row["wall_ms"], row["overlap"]), ("below_clock_resolution", 0, []))

    def test_refuses_incomplete_duplicate_or_conflicting_summary(self):
        rows = list(trace())
        for records in (rows[1:], rows[:-1], [*rows, rows[0]], [*rows, rows[1]],
                        [*rows[:-1], rows[-1].replace("invalid_clock=0", "invalid_clock=1")]):
            with self.subTest(records=records[-1:]), self.assertRaises(ValueError):
                self.analyze_log(*records)

    def test_default_off_requires_no_asset_trace(self):
        self.assertEqual(analyze_asset_io(windows(), expect_trace=False)["epochs"], [])
        with self.assertRaises(ValueError):
            analyze_asset_io(windows() + "\n" + "\n".join(trace()), expect_trace=False)


if __name__ == "__main__":
    unittest.main()
