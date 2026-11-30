# 3bute note release

3bute revision `8443da1`, sheet 6 (formerly sheet 18). From GATE_BUF follow R373 and D324
to C322 on AMP_ENV. Then follow R450 to the HOLD capacitor C357 and U10B's inverting input.
The comparator drives Q340, which discharges C322 through R456 after gate-off.

The fixture has 14 components. The ten groups in `3bute-release.pins` come from 3bute's
`ltspice/tests/voice-package-pins.txt`. U10B uses the physical package's pins 5, 6, 8, 4 and 7
for the positive input, negative input, positive rail, ground and output, respectively.

```fish
uv run wirewright render tests/fixtures/medium/3bute-release.net --use-patterns -o release.asc
```

## Powered replay

Generate both drawings. In LTspice, export each drawing's SPICE netlist as `ladder.net` and
`release.net`. On macOS, replacing the final `.end` directive with `.op` on a copy and clicking
Run writes a `.net` beside the copy. The replay uses 3bute's prepared environment and KiCad.
From the WireWright root with a sibling 3bute checkout, run the following command.

```fish
set -lx PYTHONPATH (realpath ../3bute)
uv run --project ../3bute --no-sync python tools/replay_3bute.py ladder.net release.net
```

The replay replaces one block at a time in the full voice and runs the original acceptance tests
against both exports. The release test measures the audio jack 6, 12, 17 and 35 ms after gate-off.
