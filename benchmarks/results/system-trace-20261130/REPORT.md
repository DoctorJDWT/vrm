# Elevated trace and lower-contention repeat ? 2026-11-30

## Completed actions

- Saved the open Unity scene `Assets/Scenes/Lantern of Solace.unity` in `D:/Unity/Projects/Orbit Fall/orbitfall-source (Lane-2)`. Unity `save_all` returned success and `list_open_scenes` confirmed `isDirty=false`; the Editor then closed normally. No project source changes other than the user-authorized save were made.
- Discord ignored window-close and non-force termination requests. It was subsequently closed using its visible tray **Quit Discord** command; no force kill was used. No Discord processes remained at final verification.
- User approved the retried Windows UAC prompt. A bounded four-minute CPU/GPU WPR capture completed and saved successfully (stop exit code 0). WPR is no longer recording.

## Trace limits

Raw trace: D:/Projects/General/VRM/bin/measurements/system-trace-20261130/cpu-gpu.etl
Size: 9,769,582,592 bytes (about 9.1 GiB). TraceEvent reported zero lost events. The default verbose profiles recorded about 240 million system-call enter/exit events and substantial stack/profiler traffic. Merging took additional minutes after recording stopped. The analyzer saw only seven DXGI Present start/stop pairs, insufficient to characterize the workload's presentation cadence. Most sampled CPU events lacked resolved process identity in the simple streaming analyzer; those counts must not be assigned to an application or interpreted as CPU shares. Zero reported loss does not establish complete relevant timing coverage.

Discord was still running during the traced run. It is diagnostic evidence under background load, not a low-contention performance result. The benchmark completed but its host exceeded the 60-second shutdown timeout while the system was busy saving the trace. Independent checks confirmed eventual normal display restoration and a cleared recovery journal. No causal link between that timeout and a particular application is claimed.

A future trace should explicitly enable DXGI presentation events with targeted CPU scheduling data, omit verbose system-call events, and validate coverage before a long run. Do not use this verbose configuration for timing comparisons. No speculative renderer change was made.

## Unprofiled repeat with Unity and Discord closed

Run: D:/Projects/General/VRM/bin/measurements/fps-standard-20261130-182851/
Three 35-second six-display rounds, 4K165 output, same benchmark layout and current projector build, Left focused. Other resident applications remained running; this was lower contention, not an otherwise idle or randomized A/B environment.

| Round | Center minimum FPS | Center median FPS | Longest output gap ms | Floor |
|---|---:|---:|---:|---|
| 1 | 149.6 | 164.3 | 57.52 | below |
| 2 | 164.0 | 164.9 | 14.73 | met |
| 3 | 163.9 | 165.0 | 12.41 | met |

All markers were readable; strict-refresh verdicts remained inconclusive due to observer accumulation. The severe long-soak dips did not recur in this short repeat. That does not prove they are resolved, nor isolate Discord/Unity as their cause. No speedup is claimed across different-duration, differently instrumented runs.

## Concrete fix and validation

The shutdown-timeout path in `benchmarks/desktop/run_fps.py` skipped closing the stop-event handle and copying the projector evidence log. `finish_session` now performs both in a `finally` block and preserves the timeout exception. It does not force-terminate the host or claim to cure its delay. The missing projector evidence from this run was copied after eventual shutdown.

All 26 desktop harness tests passed, including a regression simulating shutdown timeout and verifying handle release plus evidence retention. Scoped diff checks passed. Final verification: no VRM projector window, no recovery journal, one physical display, Discord absent, and WPR stopped.

## Evidence and retention

- Trace helper, ETL, summary, recorder logs: D:/Projects/General/VRM/bin/measurements/system-trace-20261130/
- Traced workload: D:/Projects/General/VRM/bin/measurements/fps-standard-20261130-181902/
- Tests: D:/Projects/General/VRM/bin/measurements/system-trace-20261130/tests.log
- Lower-contention raw logs: D:/Projects/General/VRM/bin/measurements/20261130-182856-121436-projector-children/

The raw ETL is unique diagnostic evidence and is retained for this VRM investigation; review for release after a validated targeted trace supersedes it. The temporary desktop screenshot was removed. Existing source edits, prior benchmarks and rollback artifacts were preserved.
