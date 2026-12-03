#!/usr/bin/env python3
"""Join one process's recorded Metal compile intervals to its presentation report windows."""

from argparse import ArgumentParser
from collections import defaultdict
from hashlib import sha256
import json
import math
from pathlib import Path
import re


PREFIX = re.compile(r"^\[\s*\d+\.\d{3}\] (?:\[\w+\] \[t[0-9a-f]+\] )?")
PATHS = {"display_link", "sdl_fallback"}
END_EVENTS = {"stopped", "inactive", "display_changed"}
METRICS = {
    "callback_wall", "commit_wall", "mailbox_wait", "drawable_wait", "snapshot_gpu",
    "snapshot_to_drawable", "drawable_gpu", "gpu_to_display", "displayed_gap",
    "deadline_headroom", "deadline_lateness",
}
CAPACITY = 128
BUDGET_SECONDS = 1 / 120


def fields(line, required):
    tokens = line.split()
    result = dict(token.split("=", 1) for token in tokens)
    if len(result) != len(tokens) or result.keys() != required:
        raise ValueError("Missing, unexpected or repeated evidence fields.")
    return result


def uint(value):
    if not re.fullmatch(r"\d{1,20}", value, re.ASCII) or int(value) >= 2**64:
        raise ValueError("Expected a nonnegative 64-bit counter.")
    return int(value)


def finite(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Nonfinite timestamp or timing value.")
    return number


def pipeline_epochs(summaries, intervals):
    grouped = defaultdict(list)
    for row in intervals:
        grouped[row["epoch"]].append(row)
    if grouped.keys() - summaries.keys():
        raise ValueError("Pipeline records lack their retirement summary.")
    for epoch, summary in summaries.items():
        rows = grouped[epoch]
        if (not epoch or summary["retained"] != min(summary["misses"], CAPACITY) or
                summary["retained"] != len(rows) or summary["misses"] != len(rows) + summary["dropped"] or
                sum(row["hits"] for row in rows) > summary["hits"]):
            raise ValueError("Pipeline summary does not account for retained and dropped misses.")
        previous_end = 0.0
        for ordinal, row in enumerate(rows, 1):
            if (row["ordinal"] != ordinal or row["begin"] < previous_end or
                    not 0 < row["begin"] < row["end"] or row["built"] not in (0, 1) or
                    row["stage_hits"] > 3 or not row["total_ns"] or
                    sum(row[name] for name in ("translation_ns", "functions_ns", "pipeline_ns")) > row["total_ns"] or
                    row["total_ns"] / 1e9 > row["end"] - row["begin"] + 1e-6):
                raise ValueError("Invalid pipeline ordinal, phase timer or host interval.")
            previous_end = row["end"]
    return [summaries[key] for key in sorted(summaries)]


def presentation_windows(resources, budgets):
    windows = {}
    pairs = set()
    for row in resources:
        window = row["window"]
        rows = windows.setdefault(window, [])
        if (not window or row["sample"] != len(rows) + 1 or row["host_seconds"] <= 0 or
                row["path"] not in PATHS or
                (row["path"] == "sdl_fallback") != (row["generation"] == 0)):
            raise ValueError("Invalid resource window identity.")
        if not rows:
            if row["event"] != "begin" or row["ticks"] != 1:
                raise ValueError("Resource window lacks its opening sample.")
        else:
            last = rows[-1]
            if (last["event"] in END_EVENTS or row["event"] not in END_EVENTS | {"sample"} or
                    (row["path"], row["generation"]) != (last["path"], last["generation"]) or
                    row["host_seconds"] <= last["host_seconds"] or row["ticks"] < last["ticks"]):
                raise ValueError("Resource samples changed identity or lost chronology.")
            pair = (window, row["sample"])
            timing = budgets.get(pair, {})
            if timing.keys() != METRICS or any(
                (entry["path"], entry["generation"], entry["event"]) !=
                (row["path"], row["generation"], row["event"]) for entry in timing.values()
            ):
                raise ValueError("Frame budgets do not match the resource sample.")
            pairs.add(pair)
            row["metrics"] = timing
        rows.append(row)
    if not windows or pairs != budgets.keys() or any(rows[-1]["event"] not in END_EVENTS for rows in windows.values()):
        raise ValueError("Unpaired timing records or an unfinished presentation window.")
    ordered = sorted(windows.values(), key=lambda rows: rows[0]["host_seconds"])
    if any(old[-1]["host_seconds"] > new[0]["host_seconds"] for old, new in zip(ordered, ordered[1:])):
        raise ValueError("Overlapping presentation windows are ambiguous.")
    return ordered


def join_interval(interval, windows):
    begin, end = interval["begin"], interval["end"]
    overlaps = []
    for window in windows:
        for left, right in zip(window, window[1:]):
            overlap = min(end, right["host_seconds"]) - max(begin, left["host_seconds"])
            if overlap > 0:
                overlaps.append({"path": right["path"], "generation": right["generation"],
                                 "window": right["window"], "from_sample": left["sample"],
                                 "to_sample": right["sample"], "overlap_ms": overlap * 1000})
    if not overlaps:
        relation = ("before_first_window" if end <= windows[0][0]["host_seconds"] else
                    "after_last_window" if begin >= windows[-1][-1]["host_seconds"] else "between_windows")
    else:
        fully_observed = any(rows[0]["host_seconds"] <= begin < end <= rows[-1]["host_seconds"] for rows in windows)
        relation = ("crosses_window" if not fully_observed else
                    "crosses_sample" if len(overlaps) > 1 else "contained")
    return interval | {"relation": relation, "overlap": overlaps,
                       "cpu_build_over_120_budget": interval["total_ns"] / 1e9 > BUDGET_SECONDS}


def analyze(console, *, expect_trace=True):
    epochs, intervals, resources, budgets = {}, [], [], defaultdict(dict)
    for raw in console.splitlines():
        line = PREFIX.sub("", raw, count=1)
        name, _, body = line.partition(": ")
        if name == "metal pipeline interval":
            required = {"epoch", "ordinal", "key", "begin", "end", "built", "hits", "stage_hits",
                        "translation_ns", "functions_ns", "pipeline_ns", "total_ns"}
            row = fields(body, required)
            if not re.fullmatch(r"[0-9a-f]{64}", row["key"]):
                raise ValueError("Malformed pipeline key.")
            intervals.append({key: value if key == "key" else finite(value) if key in ("begin", "end") else uint(value)
                              for key, value in row.items()})
        elif name == "metal pipeline epoch":
            row = {key: uint(value) for key, value in fields(
                body, {"epoch", "hits", "misses", "retained", "dropped"}).items()}
            if row["epoch"] in epochs:
                raise ValueError("Duplicate pipeline epoch summary.")
            epochs[row["epoch"]] = row
        elif name == "promotion resources":
            strings = {"path", "event", "platform", "thermal", "sampled_peak_thermal", "headroom_status"}
            counters = {"generation", "window", "sample", "ticks", "footprint_ok", "footprint_bytes", "resident_ok",
                        "resident_bytes", "sampled_peak_footprint_bytes", "footprint_samples", "thermal_changes",
                        "low_power", "low_power_changes", "headroom_bytes"}
            required = strings | counters | {"host_seconds"}
            row = fields(body, required)
            resources.append({key: row[key] for key in strings} | {key: uint(row[key]) for key in counters} |
                             {"host_seconds": finite(row["host_seconds"])})
        elif name == "promotion budget":
            strings = {"path", "event", "metric"}
            counters = {"generation", "samples", "over_120", "overflow", "window", "resource_sample"}
            numbers = {"p50_upper_ms", "p95_upper_ms", "p99_upper_ms", "max_ms"}
            row = fields(body, strings | counters | numbers)
            entry = {key: row[key] for key in strings} | {key: uint(row[key]) for key in counters} | {
                key: finite(row[key]) for key in numbers}
            pair = (entry["window"], entry["resource_sample"])
            metric = entry.pop("metric")
            if (metric in budgets[pair] or entry["over_120"] > entry["samples"] or
                    entry["overflow"] > entry["samples"]):
                raise ValueError("Duplicate or invalid frame-budget evidence.")
            budgets[pair][metric] = entry
    if bool(epochs) != expect_trace or (not expect_trace and intervals):
        raise ValueError("Pipeline capture was missing or unexpectedly enabled.")
    summaries = pipeline_epochs(epochs, intervals)
    windows = presentation_windows(resources, budgets)
    return {"scope": "temporal overlap in one process", "pipeline_epochs": summaries,
            "dropped_misses": sum(row["dropped"] for row in summaries),
            "presentation_windows": windows, "misses": [join_interval(row, windows) for row in intervals]}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("console", type=Path)
    args = parser.parse_args()
    raw = args.console.read_bytes()
    print(json.dumps(analyze(raw.decode()) | {"console_sha256": sha256(raw).hexdigest()},
                     indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
