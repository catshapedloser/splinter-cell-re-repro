# Splinter Cell RE iPhone validation

This repository contains the reproducible validation tools for a private Splinter Cell: Chaos Theory remaster and direct iPhone port. They measure Metal pipeline work and asset reads and compare guest input and Swap records across presentation rates. The first upload covers the tools and generated test cases. Gameplay requires a separate port build and owner-supplied game files.

## Run from a clean checkout

Use Python 3.9 or newer. Open a terminal in the repository and run the checks with Python's standard library.

```sh
python3 -B -m unittest -v
python3 -B analyze_ios_asset_io.py --asset-id Default/example.bin
```

The current suite runs 22 checks using synthetic traces. The second command returns `4ef61259956daf49`, an identifier for the example guest path. The checks require no game files, account, compiler or Simulator.

## Analyze a port capture

Run these on console logs produced by the matching port instrumentation.

```sh
python3 -B analyze_ios_pipeline_windows.py capture.txt
python3 -B analyze_ios_asset_io.py capture.txt
python3 -B analyze_ios_guest_rate.py run-30.txt run-60.txt run-120.txt
```

| Tool | What it reports |
| --- | --- |
| Pipeline windows | Shader and pipeline costs within instrumented timing windows |
| Asset I/O | Read sizes, timing, opening work, end-of-file reads and asset identifiers |
| Guest rates | Guest input bytes and Swap sequence across the three presentation settings |

Keep raw captures local and share reviewed aggregate results. See the generated cases in the test files for each log format. The testers use the instrumentation's versioned fields and reject malformed or incomplete traces.

## Reproduce the authored iPhone check

The port uses the original European Xbox campaign through an arm64 host and Metal. The expected local input has `sc3.xbe`, `Default/` and `Media/` at the root. The executable SHA-1 is `591ceeb0ee38e013ea3969ceb0196fe5cfafd891`.

```sh
shasum -a 1 "$XBOX_DISC/sc3.xbe"
test -d "$XBOX_DISC/Default" && test -d "$XBOX_DISC/Media"
```

Use a matching port build and a dedicated iPhone Simulator for a first authored mission handoff. Record ordinary touch, the original briefing and audio, the natural transition, a fresh reopen of the committed save and the application exit. Keep the guest cadence fixed while varying presentation for the 30, 60 and 120 Hz comparison.

Qualify 120 FPS on a signed physical ProMotion iPhone. Count distinct newly rendered frames actually presented, then measure CPU and GPU frame times against 8.33 ms, hitches, thermals and memory during demanding sustained play. Keep gameplay and saves consistent across presentation speeds and retain a stable 60 FPS mode. The generated tests exercise log analysis. Authored iPhone play and sustained device performance remain separate milestones.
