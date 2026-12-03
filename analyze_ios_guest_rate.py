#!/usr/bin/env python3
"""Compare the guest event stream from three private iOS replay launches."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
import re
from struct import pack


RATES = (30, 60, 120)
STEPS = 180
GESTURES = ((0, 0, 0), (255, 0, 16000), (255, 0, 16000), (255, 0, -16000), (0, 0, -16000), (0, 255, 0))
CASE = re.compile(r"^guest rate done: requested=(\d+) guest_cap=60 rows=180 clean=1$", re.MULTILINE)
EVENT = re.compile(r"^guest rate replay: step=(\d+) swap=(\d+) bytes=([0-9a-f]{44})$", re.MULTILINE)


def expected_reports():
    packet, previous = 0, None
    for i in range(STEPS):
        a, b, x = GESTURES[(i // 10) % len(GESTURES)]
        # Pinned SDL Y conversion is -1 minus the input. Both native Y axes start centered.
        payload = pack("<H8B4h", 0, a, b, 0, 0, 0, 0, 0, 0, x, -1, 0, -1)
        packet += payload != previous
        previous = payload
        yield pack("<I", packet) + payload


def one(pattern, console):
    matches = re.findall(pattern, console, re.MULTILINE)
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one complete record matching {pattern}.")
    return matches[0]


def read_replay(console):
    modes = CASE.findall(console)
    if len(modes) != 1 or int(modes[0]) not in RATES:
        raise ValueError("Missing clean replay exit or requested mode.")
    requested = int(modes[0])
    events = EVENT.findall(console)
    if (len(events) != STEPS or len([line for line in console.splitlines() if
                                    line.startswith("guest rate replay:")]) != STEPS):
        raise ValueError("Missing, repeated or malformed XInput and Swap rows.")
    frames = bytearray()
    transitions = []
    past_packet = 0
    for i, ((step, swap, report), expected) in enumerate(zip(events, expected_reports()), 1):
        actual = bytes.fromhex(report)
        if (int(step), int(swap), actual) != (i, i, expected):
            raise ValueError(f"Guest input bytes, packet transitions or Swap order differed at step {i}.")
        packet = int.from_bytes(actual[:4], "little")
        if packet != past_packet:
            transitions.append(i)
            past_packet = packet
        frames.extend(pack("<II", i, i) + actual)
    hold_ns, qpc, tsc = map(int, one(
        r"^guest rate clocks: initial_tsc=0 initial_qpc=0 frequency=3375000 held_at_step=90 "
        r"held_ns=(\d+) freeze=1 resumed=1 qpc=(\d+) tsc=(\d+)$", console))
    if not (hold_ns >= 30_000_000 and qpc > 0 and tsc > 0 and abs(tsc / 733333333 - qpc / 3375000) < .010):
        raise ValueError("The held and resumed guest clock evidence was incomplete.")
    wait, wall, guest = map(int, one(
        r"ios guest pacing: generation=1 pace_calls=180 returned_swaps=180 config=60 effective=60 "
        r"cap_changes=0 wait_ns=(\d+) return_wall_ns=(\d+) return_guest_ns=(\d+) swap_count=180 return_pc=00010E00",
        console))
    if not (0 < wait < wall and 0 < guest < wall and wall - guest >= 30_000_000):
        raise ValueError("Guest pacing was missing or its held interval disagreed with wall time.")

    rate, effective, callbacks, admitted, skipped, commits = map(int, one(
        r"promotion opportunities: event=stopped requested=(\d+) effective=(\d+) callbacks=(\d+) "
        r"admitted=(\d+) skipped=(\d+) metal_commits=(\d+)", console))
    screen_raw, ticks_raw, observed_raw, confirmed_raw = one(
        r"promotion: stopped generation=1 screen_max_hz=(\d+) display_ticks=(\d+)[^\n]* "
        r"display_hz=([0-9.]+)[^\n]* distinct_presented_swaps=(\d+)", console)
    screen, ticks, confirmed = map(int, (screen_raw, ticks_raw, confirmed_raw))
    observed = float(observed_raw)
    first_gpu = int(one(r"gpu: iOS submitted GPU Swap (\d+) for display", console))
    if (rate != requested or effective != min(requested, screen) or ticks != callbacks or
            callbacks != admitted + skipped or not 0 < commits <= min(STEPS, admitted) or
            not 1 <= first_gpu <= STEPS or not 0 <= confirmed <= commits):
        raise ValueError("Native display-link or Metal evidence was inconsistent with the replay.")
    # CADisplayLink can deliver the requested rate directly, or the application can admit a subset.
    if not 0 < observed <= screen * 1.10 or observed * admitted / callbacks > effective * 1.10:
        raise ValueError("Measured presentation opportunities exceeded their configured cap.")

    return {
        "requested_hz": requested, "effective_hz": effective, "screen_max_hz": screen,
        "guest_cap": 60, "replayed_steps": STEPS, "packet_change_steps": transitions,
        "guest_events_sha256": sha256(frames).hexdigest(), "display_callbacks": callbacks, "callback_hz": observed,
        "admitted": admitted, "skipped": skipped, "metal_commits": commits, "confirmed_displayed": confirmed,
        "first_observed_gpu_swap": first_gpu, "hold_host_ns": hold_ns, "elapsed_qpc": qpc, "elapsed_tsc": tsc,
        "guest_paced_wait_ns": wait, "guest_swap_wall_elapsed_ns": wall, "guest_swap_elapsed_ns": guest,
    }


def compare(runs):
    if sorted(run["requested_hz"] for run in runs) != list(RATES):
        raise ValueError("Expected one process at each 30, 60 and 120 Hz presentation setting.")
    hashes = {run["guest_events_sha256"] for run in runs}
    if len(hashes) != 1:
        raise ValueError("Guest input and Swap events differed across presentation settings.")
    return hashes.pop()


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("logs", type=Path, nargs=3)
    records = [read_replay(path.read_text()) for path in parser.parse_args().logs]
    print(json.dumps({"guest_events_sha256": compare(records), "runs": records}, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
