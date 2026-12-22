# VRM stability soak ? November 30, 2026

Completed six 150-second workload rounds (15 minutes total), alternating Center/Left focus, with five 10-second idle pauses. The physical output was restored to 3840?2160/165 Hz using the user's existing authorization. Observer warmup, producer startup and idle pauses increased the renderer's sampled lifetime to 1,032 seconds (about 17.2 minutes).

## Outcome

- Stability checks passed: no session crash, successful idle/resume transitions, normal shutdown, no sampled child processes remaining, no recovery journal, and one restored 4K165 physical display.
- All six markers remained readable throughout all rounds. There were no GPU readback misses. Desktop-observer coalescing means strict-refresh verdicts remain inconclusive.
- Sustained FPS acceptance failed: four of six rounds fell below the Center 150 FPS floor. This is not a performance pass.
- Renderer private memory ranged from 178.1 to 195.1 MiB (startup peak), finishing at 180.3 MiB. Handle count ranged from 814 to 834, finishing at 816. These samples show no monotonic resource growth during this run; they do not rule out slower or workload-specific leaks.

| Round | Focus | Center minimum FPS | Center median FPS | Longest observer gap, ms | Floor |
|---|---|---:|---:|---:|---|
| 1 | Center | 150.0 | 165.0 | 61.58 | below |
| 2 | Left | 21.8 | 163.2 | 244.56 | below |
| 3 | Center | 31.6 | 160.0 | 123.52 | below |
| 4 | Left | 159.3 | 164.9 | 19.02 | met |
| 5 | Center | 136.5 | 157.7 | 22.46 | below |
| 6 | Left | 155.9 | 164.8 | 18.87 | met |

Round 1's displayed minimum rounds to 150.0; the full-precision interval is below the threshold. Round 2 also had source production down to 38.9 presents/s and projector submissions down to 25.6/s, so its 21.8 observed FPS cannot be attributed only to the desktop observer. This unprofiled soak cannot determine the system/driver cause. Existing background applications were left running; CPU/GPU contention was not independently controlled. Small offline recovery tests ran early in the session, so this is a reliability workload, not a controlled before/after performance comparison.

## Additional validation

- 5 camera-process tests: blocked open/read timeouts, worker reaping, simulated reopen and frame delivery, abandoned-host cleanup. Real USB unplug/replug was not performed.
- 20 session-recovery, 13 release-recovery and 10 camera-presence tests passed. Display restoration failures and renumbering are covered with mocks; physical unplug and installed-package crash recovery were not exercised.
- Native GestureChecks passed: private-desktop placement restoration, owner guard, rejected placements, cross-pane drag, canceled presses, projected hit mapping, perspective seams, native mouse dispatch, gesture selection/resize/release.
- Live CaptureChecks passed on RTX 5090: six distinct source colors before and after process-local D3D device removal, recovery from the injected error, three capture grow/shrink/close cycles. This removes only the test process's device, not the workstation GPU or driver.
- 25 desktop harness tests passed; Release builds passed.

## Implemented

Added `run_fps.py --mode six --soak-minutes 15` (15?30 allowed). It runs six alternating-focus rounds with idle pauses, retains raw logs, samples child resources every ten seconds, and uses a duration-adjusted watchdog. Soaks cannot be combined with paired comparisons, profiling or other modes. New runs record `g7-soak-v1` and the requested duration and do not compare against the short-run reference. This initial run's setup file was generated before that metadata improvement; its invocation and six 150-second rounds establish the actual protocol. No production optimization was made without a demonstrated code cause.

## System tracing limitation

After the soak, `wpr.exe -start CPU -start GPU -filemode` failed with 0xc5585011: "Failed to enable the policy to profile system performance." This session is not elevated. `wpr -status` confirmed no recording remained. A privileged Windows scheduling/GPU trace around a reproduced dip is the next diagnostic step; source/Present stalls remain unresolved.

## Evidence

- Run, settings, resource JSONL and session/verifier/projector logs: D:/Projects/General/VRM/bin/measurements/fps-standard-20261130-173723/
- Full console: D:/Projects/General/VRM/bin/measurements/soak-15min.log
- Raw per-round child logs: D:/Projects/General/VRM/bin/measurements/20261130-173730-116624-projector-children/
- Native input: D:/Projects/General/VRM/bin/measurements/soak-native-input.log
- GPU capture/recovery: D:/Projects/General/VRM/bin/measurements/soak-capture-recovery.log
- Harness checks: D:/Projects/General/VRM/bin/measurements/soak-harness-tests.log
- WPR failure: D:/Projects/General/VRM/bin/measurements/soak-wpr-start.log
