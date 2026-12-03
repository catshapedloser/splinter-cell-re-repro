"""Generated adverse replay controls for the cross-rate report reader."""

import unittest

from analyze_ios_guest_rate import RATES, compare, expected_reports, read_replay


def fixture(rate):
    limit = min(rate, 60)
    skipped = 90 if rate == 30 else 0
    rows = [f"guest rate replay: step={i} swap={i} bytes={report.hex()}"
            for i, report in enumerate(expected_reports(), 1)]
    return "\n".join([
        "gpu: iOS submitted GPU Swap 1 for display",
        f"promotion: stopped generation=1 screen_max_hz=60 display_ticks=180 display_hz=60.00 distinct_presented_swaps=0",
        f"promotion opportunities: event=stopped requested={rate} effective={limit} callbacks=180 "
        f"admitted={180 - skipped} skipped={skipped} metal_commits={81 if skipped else 169}",
        "ios guest pacing: generation=1 pace_calls=180 returned_swaps=180 config=60 effective=60 "
        "cap_changes=0 wait_ns=2000000000 return_wall_ns=3000000000 return_guest_ns=2965000000 "
        "swap_count=180 return_pc=00010E00",
        *rows,
        "guest rate clocks: initial_tsc=0 initial_qpc=0 frequency=3375000 held_at_step=90 held_ns=35000000 "
        "freeze=1 resumed=1 qpc=10125000 tsc=2200000000",
        f"guest rate done: requested={rate} guest_cap=60 rows=180 clean=1",
    ]) + "\n"


class GuestRateTests(unittest.TestCase):
    def test_three_rates_same_bytes_and_swap_order(self):
        results = [read_replay(fixture(rate)) for rate in RATES]
        self.assertEqual([row["effective_hz"] for row in results], [30, 60, 60])
        self.assertEqual(len(results[0]["packet_change_steps"]), 15)
        self.assertEqual(compare(results), results[0]["guest_events_sha256"])

    def test_accepts_a_native_30hz_callback_stream_without_skips(self):
        source = fixture(30).replace("display_ticks=180 display_hz=60.00", "display_ticks=92 display_hz=29.97")
        source = source.replace("callbacks=180 admitted=90 skipped=90", "callbacks=92 admitted=92 skipped=0")
        self.assertEqual(read_replay(source)["callback_hz"], 29.97)

    def test_rate_set_and_digest_are_required(self):
        results = [read_replay(fixture(rate)) for rate in RATES]
        with self.assertRaises(ValueError):
            compare([results[0], results[0], results[1]])
        with self.assertRaises(ValueError):
            compare([results[0], results[1], results[2] | {"guest_events_sha256": "bad"}])

    def test_swaps_input_and_malformed_events_are_rejected(self):
        source = fixture(30)
        row = next(line for line in source.splitlines() if "step=11 swap=" in line)
        variants = (source.replace(row + "\n", ""), source + row,
                    source.replace("step=11 swap=11", "step=11 swap=10"),
                    source.replace(row, row[:-2] + "00"),
                    source + "guest rate replay: bad\n")
        for bad in variants:
            with self.subTest(bad=bad[-85:]), self.assertRaises(ValueError):
                read_replay(bad)

    def test_pacing_hold_and_runtime_cleanup_are_required(self):
        source = fixture(60)
        for a, b in (("effective=60 cap_changes=0", "effective=120 cap_changes=1"),
                     ("freeze=1 resumed=1", "freeze=1 resumed=0"),
                     ("return_guest_ns=2965000000", "return_guest_ns=3000000000"),
                     ("requested=60 guest_cap=60 rows=180 clean=1", "requested=60 guest_cap=60 rows=180 clean=0")):
            with self.subTest(a=a), self.assertRaises(ValueError):
                read_replay(source.replace(a, b))

    def test_refuses_missing_gpu_and_claims_above_active_ceiling(self):
        source = fixture(120)
        for a, b in (("submitted GPU Swap 1 for display", "submitted a CPU surface"),
                     ("effective=60 callbacks=180", "effective=120 callbacks=180"),
                     ("display_ticks=180", "display_ticks=90")):
            with self.subTest(a=a), self.assertRaises(ValueError):
                read_replay(source.replace(a, b))


if __name__ == "__main__":
    unittest.main()
