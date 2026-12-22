# VRM dip and marker review ? 2026-11-30

## Scope and plan
Review the controlled comparison's frame dips and unreadable side markers; reproduce with QPC traces; correct demonstrated defects; run focused tests and unprofiled six-display validation. Existing uncommitted work was preserved. No production renderer or capture policy changes were made in this follow-up.

## Findings and fixes

1. **Benchmark windows moved after startup.** An initial check accepted any origin on the requested monitor, but marker geometry assumed the exact requested origin. Corrected that check and anchored six-display producer windows on location/size changes. The first initial-check-only validation still lost three side markers. With persistent anchoring, raw producer logs record actual relocations (for example from the requested virtual display to X=356,Y=200) followed by correction. The final three rounds had valid markers on all six panes. The code affecting window anchoring is restricted to six-display benchmark producers, not user windows. The actor causing relocation was not identified.
2. **Coverage failures could look successful.** Non-paired runs previously returned success when Center met its floor despite invalid side markers; their aggregate comparison included zero values as FPS. Every run now emits missing-marker labels, returns a non-successful measurement for unreadable panes, and excludes those rounds from matching/aggregate comparisons. Center's floor verdict remains separately reported. Paired parsing accepts old and new log labels.
3. **Raw evidence was discarded.** Child process logs and timing files are retained beside the projector log in a unique per-round directory. If copying fails, originals remain in the temporary directory and its path is reported. Cursor/focus restoration still runs.
4. **Trace analysis omitted recorded renderer waits.** It now reports clipped capture/slot wait durations, timeouts and pending-frame wake state for the worst output interval. It explicitly distinguishes desktop-duplication intervals from matching DXGI display intervals.

## Dip diagnosis
The profiled run's longest desktop-observer gap was 96.41 ms. For the same two marker IDs, source submissions were 12.55 ms apart, projector submissions 9.39 ms apart, and exact matched DXGI statistics reported two refreshes / 12.12 ms. Desktop-observer timing exceeded the matched DXGI interval by 84.29 ms. This does not establish a 96 ms renderer or physical-panel stall. Source production also had a separate 95 ms Present stall in the run; identifying its system/driver cause requires further tracing, not a speculative change to capture selection.

All three profiled rounds met the Center floor; 0 of 93 clean windows were below 150 FPS. This is limited evidence from short runs, not proof that all dips are eliminated. No reliable production performance gain is claimed.

## Validation
- 24 desktop benchmark unit tests passed, including same-monitor displacement, raw-log preservation, clipped wait diagnostics, DXGI attribution and invalid-marker comparison exclusion.
- Release application and benchmark builds passed with zero warnings/errors.
- Scoped diff whitespace check passed.
- Final unprofiled six-display standard: three rounds, 35 seconds each, 5-second observer warmup, Center/physical output 3840?2160 at 165 Hz, five sides at 60 Hz, Left focused, neutral pose, RTX 5090 producers.
- Center minima: 151.0, 154.8, 162.6 FPS; medians: 164.9, 163.5, 165.0 FPS. All three Center-floor verdicts passed.
- All six panes had readable markers; zero readback misses. Strict refresh remained inconclusive due to observer accumulation. Side source producers remain uncapped, so skipped IDs alone do not establish side refresh failure.
- Final state: no projector window or recovery record; one physical DISPLAY1 at 3840?2160/165 Hz.

The initial profiling attempt was invalidated by a display change and camera-open failure. Desktop restoration completed; the user authorized restoring 4K165 before subsequent runs. Failed and intermediate runs remain preserved. Background applications were not terminated or continuously profiled. These runs validate correctness and instrumentation; they are not an isolated before/after renderer benchmark. A new four-pair renderer comparison was not needed because no production renderer change was made.

## Evidence

- Profiled run and analysis: D:/Projects/General/VRM/bin/measurements/fps-standard-20261130-172205/
- Initial placement-only validation (marker failure retained): D:/Projects/General/VRM/bin/measurements/fps-standard-20261130-172533/
- Final anchored validation: D:/Projects/General/VRM/bin/measurements/fps-standard-20261130-172923/
- Relocation evidence: D:/Projects/General/VRM/bin/measurements/20261130-172930-104976-projector-children/round-axfr8xzg/
- Test output: D:/Projects/General/VRM/bin/measurements/dip-review-tests-final.log

Further renderer optimization should wait for a reproducible gap in exact DXGI presentation or capture/submission traces. A separate system scheduling/Present trace would be appropriate for the source-side stalls; panel scanout still requires independent measurement.
