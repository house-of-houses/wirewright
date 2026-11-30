# 3bute pulse shaper

Sheet 9 of 3bute revision `e8db0df` supplies the seven parts in this layout fixture. Trace RBUF
through R330 and through C310 in series with R331. Both paths meet at Q341's base. The collector
feeds the output and R335. The emitter connects to R334 and C362.

The placement pattern draws both input branches left to right.

```fish
uv run wirewright render tests/fixtures/medium/3bute-pulse.net --use-patterns -o pulse.asc
```

The regression checks all eight pin groups and the external labels RBUF, COLLECTOR, FIVE, VCC,
and 0. The SPICE input has no port declarations, so the renderer labels every named net.
Waveform measurements belong to the powered voice with its source and load.

`3bute-pulse-shorted.asc` preserves the HOLA failure from WireWright revision `562297d`.
Its collector and emitter wires overlap at x = 496 between y = 176 and y = 272.
