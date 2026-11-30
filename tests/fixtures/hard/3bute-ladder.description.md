# 3bute filter ladder

3bute revision `8443da1`, sheet 4 (formerly sheet 13). Follow DRIVE_W through C332 and R400
to Q320. Follow FEEDBACK through C331, R404 and RV309 to Q321. Read up the two columns from
their common tail to TOPL and TOPR. Each of C18, C19, C24 and C26 bridges one pair of stages.
RV309 models the conducting track of the original pot with its wiper strapped to pin 3.

The fixture has 25 components. The 22 groups in `3bute-ladder.pins` come from the corresponding
physical pins in 3bute's `ltspice/tests/voice-package-pins.txt`.

```fish
uv run wirewright render tests/fixtures/hard/3bute-ladder.net --use-patterns -o ladder.asc
```

For the powered check, the complete voice supplies the tail current, feedback loop and loads.
At the nominal trim the period between the first two ringing peaks must be 1.5–2.5 ms.
The two trim extremes must bracket 2 ms.
[Replay both drawings](../medium/3bute-release.description.md#powered-replay)
