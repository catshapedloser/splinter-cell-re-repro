#!/usr/bin/env python3
"""Check and join one complete iOS process's extracted-asset I/O measurements."""

from argparse import ArgumentParser
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re

from analyze_ios_pipeline_windows import PREFIX, analyze, fields, finite, join_interval, uint


OPERATIONS = ("lookup", "open", "seek", "read", "load")
PREFIX_SIZE = 16
LATER_PER_OP = 16
BUDGET_SECONDS = 1 / 120
RESULTS = {"lookup": {"ok"}, "open": {"ok", "reused", "failed"}, "seek": {"ok", "failed"},
           "read": {"ok", "short", "empty", "failed"}, "load": {"ok", "failed"}}



def asset_identity(path):
    normalized = path.replace("\\", "/")
    if normalized[:2].upper() == "D:":
        normalized = normalized[2:]
    names = [part for part in normalized.split("/") if part and part != "."]
    if not names or names[0].upper() not in {"DEFAULT", "MEDIA"} or any(
            name == ".." or ":" in name for name in names):
        raise ValueError("Use a guest path rooted under Default or Media.")
    ident = 14695981039346656037
    for name in names:
        for byte in name.encode() + bytes([92]):
            ident = ((ident ^ (byte - 32 if 97 <= byte <= 122 else byte)) * 1099511628211) % (1 << 64)
    return f"{ident:016x}"


def parse_interval(body):
    words = {"op", "root", "asset", "result"}
    clocks = {"begin", "end"}
    counters = {"epoch", "seq", "offset", "requested", "completed"}
    raw = fields(body, words | clocks | counters)
    row = {k: raw[k] for k in words} | {k: uint(raw[k]) for k in counters} | {k: finite(raw[k]) for k in clocks}
    op, result = row["op"], row["result"]
    asked, got = row["requested"], row["completed"]
    if (not row["seq"] or row["root"] not in {"default", "media"} or
            not re.fullmatch(r"[a-f0-9]{16}", row["asset"]) or result not in RESULTS.get(op, set()) or
            not 0 < row["begin"] <= row["end"]):
        raise ValueError("Invalid campaign asset interval.")
    if op == "read":
        correct = {"ok": got == asked, "short": 0 < got < asked, "empty": got == 0, "failed": got == 0}
        if not asked or not correct[result]:
            raise ValueError("Read outcome disagrees with requested and returned bytes.")
    elif asked or (op not in {"read", "seek"} and row["offset"]) or (got and (op != "load" or result != "ok")):
        raise ValueError("Invalid byte counters for the asset operation.")
    return row


def verify_epoch(summary, rows, totals):
    if not summary["epoch"] or totals.keys() != set(OPERATIONS) or sum(row["count"] for row in totals.values()) != summary["seen"]:
        raise ValueError("Missing operation totals or invalid asset epoch.")
    by_seq = {row["seq"]: row for row in rows}
    startup = min(PREFIX_SIZE, summary["seen"])
    if (len(by_seq) != len(rows) or any(seq > summary["seen"] for seq in by_seq) or
            set(range(1, startup + 1)) - by_seq.keys() or len(rows) != summary["retained"] or
            len(rows) + summary["omitted"] != summary["seen"]):
        raise ValueError("Missing startup rows or inconsistent asset trace retention.")
    early = Counter(by_seq[index]["op"] for index in range(1, startup + 1))
    for operation, total in totals.items():
        kept = [row for row in rows if row["op"] == operation]
        durations = [row["end"] - row["begin"] for row in kept]
        count, requested, completed = total["count"], total["requested"], total["completed"]
        if (count < early[operation] or
                len(kept) != early[operation] + min(LATER_PER_OP, count - early[operation]) or
                (operation == "read" and completed > requested) or
                (operation != "read" and requested) or (operation not in {"load", "read"} and completed) or
                not sum(value > BUDGET_SECONDS for value in durations) <= total["over_120"] <= count or
                (not count and total["max_ns"]) or
                abs(total["max_ns"] - round(max(durations, default=0.0) * 1e9)) > 1):
            raise ValueError("An operation's coverage, byte counts or longest duration do not match.")
        for key in ("requested", "completed"):
            observed = sum(row[key] for row in kept)
            if observed > total[key] or (len(kept) == count and observed != total[key]):
                raise ValueError("Operation byte totals disagree with their retained rows.")
    if summary["invalid_clock"]:
        raise ValueError("Recorder rejected one or more clock intervals.")


def analyze_asset_io(console, *, expect_trace=True):
    epochs, rows, totals = {}, defaultdict(list), defaultdict(dict)
    pipeline_trace = False
    for raw in console.splitlines():
        name, _, body = PREFIX.sub("", raw, count=1).partition(": ")
        if name == "asset io interval":
            row = parse_interval(body)
            rows[row["epoch"]].append(row)
        elif name == "asset io totals":
            data = fields(body, {"epoch", "op", "count", "requested", "completed", "over_120", "max_ns"})
            epoch, op = uint(data.pop("epoch")), data.pop("op")
            if op in totals[epoch]:
                raise ValueError("Duplicate asset operation totals.")
            totals[epoch][op] = {key: uint(value) for key, value in data.items()}
        elif name == "asset io epoch":
            data = fields(body, {"epoch", "seen", "retained", "omitted", "invalid_clock"})
            row = {key: uint(value) for key, value in data.items()}
            if row["epoch"] in epochs:
                raise ValueError("Duplicate asset epoch summary.")
            epochs[row["epoch"]] = row
        elif name == "metal pipeline epoch":
            pipeline_trace = True
    if rows.keys() - epochs.keys() or totals.keys() != epochs.keys() or bool(epochs) != expect_trace:
        raise ValueError("Asset capture was missing, unfinished, or unexpectedly enabled.")
    report_windows = analyze(console, expect_trace=pipeline_trace)["presentation_windows"]
    result = []
    for index in sorted(epochs):
        verify_epoch(epochs[index], rows[index], totals[index])
        joined = []
        for row in sorted(rows[index], key=lambda item: item["seq"]):
            duration = row["end"] - row["begin"]
            if duration:
                annotated = join_interval(row | {"total_ns": duration * 1e9}, report_windows)
                for key in ("cpu_build_over_120_budget", "total_ns"):
                    annotated.pop(key)
            else:
                annotated = row | {"relation": "below_clock_resolution", "overlap": []}
            joined.append(annotated | {"wall_ms": duration * 1000, "wall_over_120_budget": duration > BUDGET_SECONDS})
        result.append(epochs[index] | {"totals": totals[index], "intervals": joined})
    return {"scope": "extracted campaign file I/O correlated to one process's reporting windows",
            "epochs": result, "presentation_windows": report_windows}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("console", type=Path, nargs="?")
    parser.add_argument("--asset-id", metavar="GUEST_PATH")
    args = parser.parse_args()
    if (args.console is None) == (args.asset_id is None):
        parser.error("Supply either one process log or --asset-id.")
    if args.asset_id is not None:
        print(asset_identity(args.asset_id))
        return
    document = args.console.read_bytes()
    result = analyze_asset_io(document.decode())
    print(json.dumps(result | {"console_sha256": sha256(document).hexdigest()}, indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
