# VRM performance review council

## Six-monitor capture allocation and source stalls, November 30, 2026

The projection recovery harness also exercises repeated first-frame failures, independent later outages, cancellation during reconnect, and native swap-chain rebuilding after a DXGI invalid-call failure. On the RTX 5090 the private window recovered fresh pixel values after rebuilding. A recovery attempt that displays one frame and immediately fails now consumes the original eight-second retry budget. [Recovery logic](ProjectionRecovery.cs) · [Recovery checks](benchmarks/capture/RecoveryChecks.cs) · [Native capture replay](benchmarks/capture/Program.cs)

**The 150 FPS Center floor remains unmet.** In the earlier profiled run, the weakest round-one interval lasted 1.00817 seconds. The producer entered Present 149 times (147.79/s), capture selected 149 frames, the projector submitted 149 Center frames, and the observer counted 144 (142.83/s) with three accumulated updates. The longest producer submission gap was 74.02 ms, including 73.99 ms inside synchronized Present. Capture selection and Center submission had gaps of 44.71 and 44.86 ms in the same interval. This places a measurable stall upstream of frame selection. The underlying driver or scheduling cause remains unresolved. The earlier unprofiled 149.6 FPS miss had a 56.97 ms projector marker gap and a 66.88 ms output gap in round one. Its log lacks the aligned timestamps needed to attribute that particular miss. [Profile replay](benchmarks/desktop/center_selection.py) · [Profiled measurements](bin/measurements/fps-standard-20261130-091609/six-verification.log) · [Unprofiled baseline](bin/measurements/fps-standard-20261130-093255/six-verification.log)

The capture path now gets the D3D11 texture through the capture frame's native surface interface, avoiding a managed surface wrapper on every pane copy. Across two unprofiled sessions of 156 seconds each, render-thread allocation fell from 224,058,008 to 44,337,888 bytes (80.2%). Process-wide Gen 0 collections fell from 112 to 78, with 24,499 and 24,535 projector presents respectively. The change is retained for the measured allocation reduction. Three offscreen capture cycles also verified pixel color and dimensions after growth and shrinkage and verified cleanup on source closure. [Baseline projector](bin/measurements/fps-standard-20261130-093255/six-projector.log) · [Candidate projector](bin/measurements/fps-standard-20261130-094846/six-projector.log)

One unprofiled three-round standard tested the candidate with the same setup hashes and DesktopMotion binary. Center output minima were **144.9, 153.9 and 162.3 FPS** and medians were 164.9, 161.4 and 164.8. Round one contained a clean 144.95 FPS interval with a 71.13 ms output gap. Its slowest producer interval delivered 148.6 FPS, with 71.57 ms inside Present. Producer and observer report on independent intervals. Four nonfocused sides briefly fell to 29.8 FPS while the controller trialed its 30 FPS tier. The two later rounds passed the Center floor. Strict refresh was inconclusive throughout and the standard exited 1. Normal floor runs now retain the existing producer and scored output interval summaries after observation. The host restored window placements and the single G7 at 3840 × 2160, 165 Hz. The starting foreground window was restored separately and verified by handle. [Candidate verification](bin/measurements/fps-standard-20261130-094846/six-verification.log) · [Host log](bin/measurements/fps-standard-20261130-094846/six-host.log)

## Six-monitor pacing and floor scoring, November 30, 2026

The current projector passed four display-free six-pane controller checks. With Left delivering 55 FPS against its 60 FPS goal, a protected Center delivering 155 FPS and four other panes at 60 FPS, the first trial caps those four panes at 30 FPS. The previous mean included Center and selected a 60 FPS trial that could not reduce any pane's work. With Center focused and only one active 60 FPS side, the controller also trials 30 FPS. With the other sides idle and Center protected, the controller leaves the tier off. A lower requested Center budget allows an effective trial again. These checks exercise the production controller with specified rates. [Pacing checks](benchmarks/pacing/Program.cs)

The output observer now scores each interval using the full precision of its distinct-ID count divided by its measured QPC duration. Previously it rounded to one decimal before scoring. The regression includes 150 IDs in 1.0001 seconds (149.985 FPS, below the floor) and the same count in exactly one second (met). Rescoring the 384 saved raw intervals from ten November 29 verification logs produced 372 intervals free of coalescing, unread samples and invalid markers. Two of those fell below 150 FPS. No historical clean interval changed sides of the threshold. [Observer](benchmarks/desktop/OutputObserver.cs) · [Replay check](benchmarks/desktop/test_verify.py)

The six-monitor standard ran on the RTX 5090 and 3840 × 2160, 165 Hz G7 with Left focused. Three 35-second rounds produced Center minima of 142.8, 161.7 and 163.3 FPS and medians of 163.1, 164.0 and 164.9. All five side medians were 59.9–60.0 FPS. All 93 clean Center intervals met 150 FPS. Three coalesced updates in the lowest interval made the first round inconclusive, so the three-round floor qualification returned exit 1. Strict 165 Hz delivery was inconclusive in every round. The session restored the sole active physical primary at its starting resolution and refresh rate. The measured Vrm.dll SHA-256 was `24203ee72fe77d28b2674eb73bc900cfec8caa72aca45504c00f92ed9e3eda1e`. [Verifier log](bin/measurements/fps-standard-20261130-091609/six-verification.log) · [Host log](bin/measurements/fps-standard-20261130-091609/six-host.log)

An independent offscreen Windows Graphics Capture check on the same GPU recreated a source window three times, grew and shrank its swap chain, and verified captured pixel color and size. Closing the source cleared its last texture in each cycle. [Capture regression](benchmarks/capture/Program.cs)

A separate standard run disabled the optional frame-selection tracing and used the final working-tree Release Vrm.dll (`236536ac5382c5613bf0506b512bc83f4f7ce7797c58c2547572a62e6e846d71`). Center minimum/median FPS was 149.6/165.0, 159.6/164.8 and 159.2/163.0. The first round had a clean interval below the 150 floor. The next two passed. Strict 165 Hz delivery was inconclusive throughout. The verifier returned 1, the host restored starting window placements, and a separate display enumeration confirmed the G7 alone at its original 3840 × 2160, 165 Hz with no pending recovery journal. [Standard verification](bin/measurements/fps-standard-20261130-093255/six-verification.log) · [Session log](bin/measurements/fps-standard-20261130-093255/six-host.log)

## Recurring G7 FPS standard, November 29, 2026 evening

### Queue depth and Center selection follow-up

**Protecting Center during side focus.** Four counterbalanced 35-second six-monitor trials ran baseline, candidate, candidate, baseline. The baseline Center minimums were 139.3 and 139.9 FPS and the candidate minimums were 148.0 and 150.9 FPS. The adaptive tier stayed off throughout the complete scored trace intervals in all four trials. These runs show ordinary variation and cannot attribute a gain to the new policy. [Normal paired results](bin/measurements/fps-standard-20261129-203119/pairs.json)

An isolated diagnostic build forced the same 60 FPS tier on both versions with Left focused. Giving Center its configured 165 FPS capture budget raised its observed median from 60.0 to 155.0 FPS and its minimum from 59.5 to 146.0. Each of the five side medians was 60.0 FPS in both arms. The minimum still missed the 150 FPS floor. Each arm had two coalesced observer updates, leaving strict delivery inconclusive. The production build retains automatic tier selection. [Forced-tier results](bin/measurements/fps-standard-20261129-203637/pairs.json)

Four 35-second six-monitor trials used the same reference binaries. Queue depths ran in the order 1, 2, 2, 1 with Left focused. Depth one gave source-Present-to-desktop p50 latencies of 36.09 and 36.14 ms. Depth two gave 43.57 and 42.06 ms. Center minima were 144.9 and 139.4 FPS at depth one, and 134.7 and 145.8 FPS at depth two. All five side medians stayed between 59.9 and 60.0 FPS. Both settings missed the 150 FPS floor in both trials, so the latency improvement alone did not qualify depth one as the default. Observer coalescing limited strict loss counts. [Trial logs and results](bin/measurements/queue-depth-20261129-201842/summary.json)

A separate depth-two trace captured a nine-second stretch with Left focused and the adaptive limit on other panes set to 60. The compositor presented about 165 times per second while selecting only 60–61 Center frames per reporting interval. The observed Center minimum fell to 59.5 FPS. In the second round, 34 complete trace intervals averaged 164.94 Center frames dequeued, 6.53 superseded and 158.40 selected per second. A targeted experiment can vary the nonfocused Center limit and measure the effect on both Center and the focused side. [Projector trace](bin/measurements/fps-standard-20261129-202424/six-projector.log) · [Output measurements](bin/measurements/fps-standard-20261129-202424/six-verification.log)

### Reference build

The six-monitor run repeated the earlier uncapped follow-active workload on the RTX 5090 with the same producer DLL, six independent adapters, queue depth two, borderless 4K165 Center, five 60 Hz sides, neutral pose and Left foreground. All three 35-second rounds met the **150 FPS Center floor** across 32 complete output intervals each. Center medians were 157.2, 159.8 and 161.0 FPS. The respective minimums were 154.0, 155.1 and 155.0. Desktop Duplication coalesced two updates per round, so strict 165 Hz delivery remains inconclusive. Measurements end at Windows desktop updates, before panel scanout.

| Monitor | Previous median FPS | Current median of round medians | Previous worst interval | Current worst interval |
| --- | ---: | ---: | ---: | ---: |
| Center | 159.0 | 159.8 | 144.0 | 154.0 |
| Left | 59.8 | 59.9 | 58.9 | 59.0 |
| Right | 59.9 | 60.0 | 59.6 | 59.5 |
| Monitor 4 | 59.9 | 59.9 | 59.6 | 59.5 |
| Monitor 5 | 59.9 | 60.0 | 59.6 | 59.5 |
| Monitor 6 | 59.9 | 60.0 | 59.6 | 59.5 |

The previous run had one 35-second round and three coalesced updates. Sustained rates were close across builds. The current floor held across more intervals, although the before/after comparison cannot isolate any single optimization. [Prior six-monitor log](bin/measurements/matched-monitor-count/6-floor-follow-active-caps-verification.log) · [Current six-monitor log](bin/measurements/fps-standard-20261129-195910/six-verification.log) · [Repeat command and scoring](benchmarks/README.md#recurring-g7-fps-comparison)

Two five-pane controls used three 60-second rounds each. **Window mode** reproduced the earlier zone rectangles and median FPS of 165, 165, 165, 164 and 164 in every round. In the first center-focused round, the minimums fell by one FPS per zone and skipped IDs increased from 0/2/21/35/40 to 3/10/31/48/53. All markers were valid with zero GPU readback misses. **Five virtual monitors** recorded Center medians of 127.5, 142.1 and 126.8. Each round had one accumulated observer update and was inconclusive for strict delivery. The earlier five-monitor qualification used different side-adapter assignments, so its 25.5 FPS first-round Center median is a topology-dependent comparison. [Window scores](bin/measurements/fps-standard-20261129-195138/window/summary.json) · [Five-monitor log](bin/measurements/fps-standard-20261129-195138/monitor-verification.log)

## Tracked Window mode with a physical desktop and four app zones, November 29, 2026

The final 60-second test used five moving D3D11 windows on the single 3840 × 2160, 165 Hz Odyssey G7. One producer ran on the physical desktop projected into Center. Four window captures filled the surrounding zones. VRM drew the five tracked surfaces into one output swap chain. The benchmark held the head pose and sampled an identifying pixel in each surface immediately before Present.

| Zone | Minimum distinct frames/s | Median distinct frames/s | Skipped producer IDs | Longest gap |
| --- | ---: | ---: | ---: | ---: |
| Center, including the desktop | 164 | 165 | 0 | 10.12 ms |
| Left | 164 | 165 | 2 | 10.44 ms |
| Right | 163 | 165 | 21 | 12.44 ms |
| Monitor 4 | 163 | 164 | 35 | 12.09 ms |
| Monitor 5 | 163 | 164 | 40 | 12.09 ms |

Every sampled marker was valid, with zero GPU readback misses. One-second bins can contain 164 or 166 IDs as frame timing crosses an interval boundary. Skipped IDs and gaps exceeding the 6.06 ms refresh interval show the five zones missed strict 165 FPS delivery before scanout. The Center producer had no missing IDs over this observation. Windows excludes the projector from desktop capture to prevent a recursive image. This means Desktop Duplication cannot independently qualify physical presentation in this mode. [Final run](bin/measurements/window-picker-final-delivery.log)

The first physical-desktop run, before enabling the renderer’s short retained-frame queue for that source, measured 160 minimum and 164 median distinct Center IDs/s with 64 skipped IDs. An intermediate follow-up lost sight of the desktop marker when focus went outside the workload. The final test held the marker directly beneath the projector and confirmed Center focus. The comparison includes changes to workstation activity and the verifier, which limits attribution to queuing alone. [First run](bin/measurements/window-main-delivery.log) · [Occluded-marker run](bin/measurements/window-switcher-pacing.log)

The earlier five-virtual-monitor controls isolate the largest measured loss to source pacing with multiple active virtual displays. With the projector closed, adding four moving windows reduced the borderless center producer from approximately 165 to 31.8 presents/s. The measured background and pane GPU passes in the projected monitor test each took under 0.04 ms at p95. Window mode removes the virtual displays while retaining separate captures and draws for occupied zones.

One click selected an app thumbnail, a projected click reached its native control, and moving the main desktop to the portrait Left zone moved the former Left app into Center. Clicking the projected Start button activated the same Windows shell foreground as the physical Windows key on this workstation. Dragging the app between tracked zones worked. [Switcher and desktop input](bin/measurements/window-switcher-input.log)

Edge held the assigned 893 × 893 zone in browser fullscreen. Halo Infinite held that zone in borderless mode for ten seconds after selection by thumbnail and returned to its original 3840 × 2160 native rectangle when moved back to the main desktop. Gameplay input, game FPS and input latency remain unmeasured. [Edge fullscreen](bin/measurements/window-switcher-edge-final.log) · [Halo borderless](bin/measurements/window-picker-halo.log)

## Native Window mode comparison, November 29, 2026

The RTX 5090 and Odyssey G7 delivered about six times as many distinct center frames per second with five native windows as with the five-monitor projector. Both workloads used moving D3D11 windows with the same per-role render buffer dimensions. The native center rendered at 1920 × 1080 and occupied 1772 × 991 physical pixels. Each native app retains its own swap chain. Windows composes one physical desktop and VRM performs zero pane captures or projector draws.

| Five moving windows on the 3840 × 2160, 165 Hz G7 | Center minimum / median observed IDs/s | Longest observed center gap | Observer accumulated updates |
| --- | ---: | ---: | ---: |
| Monitor mode, center focused | 20.2 / 26.2 | 166.42 ms | 0 |
| Window mode, center focused, first run | 159.9 / 164.0 | 17.81 ms | 97 |
| Window mode, center focused, second run | 143.0 / 157.0 | 17.76 ms | 703 |
| Window mode, left focused | 152.0 / 160.0 | 18.21 ms | 361 |
| Window mode, focus outside workload, first run | 161.0 / 164.1 | 18.28 ms | 63 |
| Window mode, focus outside workload, final run | 161.0 / 164.2 | 24.22 ms | 62 |

The last two runs used the revised fullscreen event handler. Windows declined the requested center focus in both. The observer also reported three and five readback misses respectively. [Final five-window run](bin/measurements/window-mode-current-verification.log)

The first three native rounds each ran for 60 seconds with zero invalid markers and zero unread samples. The Right and Monitor 5 zones reached medians of 165.0 observed IDs/s in all three. Left and Monitor 4 tracked the center. The observer coalesced updates in every round, so the benchmark cannot separate every missed desktop sample from an actual missed frame. It does not establish sustained 165 FPS. Across the first three rounds, median time from the center source’s Present call to the corresponding desktop update was 24.12–25.61 ms, compared with 174.36 ms in the normal Monitor mode run. These timings end at the Windows desktop. [Monitor baseline](bin/measurements/five-normal-final.log) · [Three native rounds](bin/measurements/window-mode-verification.log) · [Native control](bin/measurements/window-mode-final-verification.log)

**Halo Infinite.** The picker placed the actual borderless game window in Center, then Monitor 4, then Center again. Its window held the exact requested rectangles for 12, 6 and 5 seconds respectively. After VRM closed, it retained its original 3840 × 2160 rectangle through four more seconds of polling. The G7 stayed at 165 Hz. The check exercised window placement. In-match frame rate, aim and input latency remain unmeasured. [Halo picker test](bin/measurements/window-mode-halo-picker.log)

**Microsoft Edge.** Title-bar dragging, numbered hotkey assignment and maximizing worked. Browser fullscreen initially escaped the zone. After fixing resize handling, a fresh Edge profile entered real browser fullscreen through DevTools and held the Center rectangle. At 150% scaling, the content viewport grew from 1159 × 570 to 1182 × 661 CSS pixels, then returned to its original size on exit. Edge can briefly cover the display during the transition. The final fullscreen check used the browser automation command because Windows declined foreground keyboard input. [Drag, shortcut and maximize](bin/measurements/window-mode-edge-2.log) · [Fullscreen state and viewport](bin/measurements/window-mode-edge-cdp.log)

**Mode switching.** The settings buttons switched from the single physical output to five virtual monitors plus the G7, then back to the single G7. The projector and tracking process exited during the return. Windows declined the cursor-position restore call in this run. VRM logged that separately and verified the restored display mode. [Switch test](bin/measurements/window-mode-switch-final.log)

## Five-monitor workstation review, November 29, 2026

**The saved five-monitor layout missed the 165 FPS center target.** The RTX 5090 drove the Odyssey G7 at 3840 × 2160 / 165 Hz. The virtual center used the same mode. The four sides used 1080 × 1920, 1080 × 1080, 1920 × 1080 and 1080 × 1080, each at 60 Hz. Each pane ran a native moving window with a unique frame marker. One Desktop Duplication observer sampled all five markers on the physical Windows desktop.

| Final 60-second round | Foreground | Center source presents/s, median | Center on G7, minimum / median IDs/s | Missing center IDs | Longest center gap | Result |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| 1 | Center | 34.0 | 19.0 / 25.5 | 499 | 157.82 ms | Below target |
| 2 | Center | 36.7 | 19.1 / 27.8 | 524 observed | 166.94 ms | Inconclusive, observer accumulated 6 updates |
| 3 | Side | 30.6 | 19.7 / 24.2 | 391 | 192.40 ms | Below target |

The two complete rounds delivered median side rates of 22.3–25.4 distinct frames/s. Both had zero accumulated updates, unread samples and invalid markers. The original build's visible baseline recorded a center median of 22.7 and a 205.75 ms gap. Its projector log supplied 55 complete reporting windows and missed the old 56-window coverage threshold. Workstation activity and source pacing varied between runs, which limits the attribution of the before/after difference.

**Where frame time went.** On the final build the GPU background and pane passes took 0.025 and 0.036 ms p95 respectively across 198 sampled presents. Center dequeue to Present took 0.82 ms p95. A 165 Hz refresh allows 6.06 ms. The center application was already producing only 30.6–36.7 presents/s in the five-producer runs, and additional frame IDs went missing between production and projection. The measurements end at Windows desktop updates, before panel scanout.

**Controls and experiments.** Balancing the four sides evenly across the two side adapters delivered center medians of 19.8–20.2 IDs/s over three rounds. The original monitor assignment was retained. Limiting side capture brought the observed center medians to 26.7–29.6, but the sides fell to roughly 16–17 IDs/s and every round had sampler loss. With the balanced topology and the compositor, tracker and observer closed, a borderless center producer alone submitted 164.9–165.1 FPS over a 20-second sample. Adding four moving windows lowered its median to 31.8 FPS. With five windowed producers the center median was 165.0, with a minimum of 34.0. These controls measure application presents only.

With the normal workspace running and only the borderless center test window moving, the projector reached 165.0 unique IDs/s in its best interval, with a median of 59.6 and 394 skipped IDs. The output observer recorded 61.0 median IDs/s and one accumulated update, making exact physical loss counts inconclusive. Window placement history had moved the first attempt's test window to the left monitor. Making benchmark windows transient kept the repeat on the center display. [Center-motion log](bin/measurements/five-center-visible.log)

A final 60-second run through the normal launcher with window history active and corrected benchmark windows delivered 26.2 median center IDs/s, with a minimum of 20.2, 522 missing IDs and a longest gap of 166.42 ms. All five markers were visible, with zero unread samples and zero accumulated updates. [Normal-launch verification](bin/measurements/five-normal-final.log)

**Changes retained from the review**

- The tracked renderer binds the common D3D11 pipeline once for all panes, skips polling unchanged capture pools and skips bitmap rendering for hidden FPS counters. The center's retained-frame path still drains on its next present.
- The tracker writes directly into a reusable pose packet and the projector reads each packet into its final float array. On a 150-pose replay of the saved geometry, median calculation and packet assembly fell from 0.764 to 0.494 ms. The replay included the original packet allocation on both sides of the comparison. Regression tests check flat and curved clip coordinates against the editor projection.
- Window history skips rebuilding match indexes when every eligible window already has a saved identity. Tray registration, snipping controls, wallpaper selection, driver setup, recovery and packaging were reviewed for their effect on steady-state rendering. They run outside the pane draw loop.
- The verifier follows the saved enabled roles, pauses camera auto-hide during the test, and samples all markers with one observer. It aligns producer statistics to the observation period and uses measured reporting-window durations. Missing monitor capacity or failure to configure the saved layout stops qualification.

The workstation logs include binary hashes, display IDs and per-pane results. [Final qualification](bin/measurements/20261129-103351-80012-verification.log) · [Projector timings](bin/measurements/20261129-103351-80012-projector.log) · [Visible baseline](bin/measurements/five-baseline-visible.log) · [Source-only controls](bin/measurements/five-driver-control.log)

## Earlier three-monitor review

Reviewed the Windows compositor and capture code, input routing, webcam tracking and layout tools, session launch and recovery, temporary-adapter helper, and the desktop and cross-language benchmark harnesses. The review used existing G7 logs, source inspection, release builds, smoothing tests, and display-free experiments. The isolated-adapter comparison remains pending.

| Priority | Finding | First change and acceptance check |
|---|---|---|
| 1 | The default verifier can stall its own side observers. The parent leaves their stdout pipes unread while consuming other processes. A display-free Windows reproduction blocked on 6,960 bytes, equivalent to 60 ordinary observer rows. See benchmarks/desktop/verify.py, measure(). | Drain every pipe concurrently or redirect to separate files. Test with three concurrent producers emitting more than one minute of logs. Check all exit codes, duration and interval coverage. |
| 1 | Three samplers duplicate the same physical G7 output. Each creates a D3D device, copies a pixel, flushes and attempts readback. Invalid marker pixels also reset the last ID and can hide a gap across an occlusion. See benchmarks/desktop/OutputObserver.cs, Measure(). | Gather the three tagged pixels in one acquired frame, use one staging readback and one update timestamp. Mark periods of missing visibility or observer overload as inconclusive. Compare source rate with the observer enabled and disabled. |
| 1 | The shared-adapter slowdown reaches the producer. Median source rates were 5.1, 4.8 and 4.7 FPS for left, center and right. The benchmark picks the adapter owning the virtual display. Actual game adapter selection can differ. | Record the producer and compositor adapter LUIDs and executable hashes. Hold resolution, refresh, focus and motion constant across shared and isolated adapters. Repeat using explicit RTX rendering and the target game. |
| 2 | After a stall the center pool can have three frames ready. Update() inspects at most two. A coalesced wake can leave the last update waiting when the desktop goes idle. See PaneCapture.cs and ProjectionRenderer.cs. | Drain up to the pool capacity. Preserve the existing policy for a fresh frame pair. Feed three numbered frames, stop the source, and check that the last frame appears without another capture arrival. |
| 2 | The timing lists stop accepting samples after 4,096 entries, about 25 seconds at 165 FPS. The final render-thread summaries can omit a late stall. The separate verifier logs have their own timing windows. | Use a bounded histogram over the full session and report worst gap with elapsed time. Inject a late stall offline and verify it appears in the summary. |
| 2 | Desktop cursor pixels travel with the captured pane. The low-level mouse hook enumerates panes through an interface for every move and shares a message thread with a half-second window scan. See SplitPointer.cs and SettingsPlacement.cs. | Eliminate the per-move enumerator and trigger window placement from relevant window events. Measure cursor-only motion with a high-speed camera. If still needed, trial drawing the Windows cursor at the latest projected position, preserving native focus, hotspot, cursor visibility and editor behavior. Measure game-rendered crosshairs separately. |
| 2 | A transient display setup failure can replace a saved custom layout with defaults. Display restoration runs before window and cursor restoration, so a failed display call can skip later cleanup. See prototypes/webcam/desktop_session.py, run_layout() and session(). | Use defaults for the recovery session only. Attempt each restoration step even if an earlier one fails. Test with mocked topology and disappearing windows before another live test. |
| 3 | Static wallpaper is copied at full output resolution for every present, then some pixels are covered by panes. At 8K120 the copy payload is 15.9 GB/s. This is a calculated workload, not a measured GPU bottleneck. | Add GPU timestamps around wallpaper and pane passes and compare black, picture and live wallpaper. Flip-discard gives no guarantee that an old back buffer contains the previous wallpaper. |
| 3 | Dragging rebuilds the editor grid as well as the changing outline. An offline 400-resize geometry test measured 0.54 ms median and 0.68 ms p95 before Tk drawing or IPC. See prototypes/webcam/monitor_settings.py, draw(). | Retain the stationary grid and update moving canvas items. Coalesce intermediate motion while always delivering the final release coordinates. Verify snapped positions and projected opposite-corner stability. |

The alternate Python/OpenGL preview copies full images through CPU memory. The desktop launcher uses the native D3D compositor, so optimizing the alternate preview would affect a different execution path. The webcam worker already suppresses stationary pose updates. The existing language comparison measures a small physical-source compositor and an offscreen copy workload. Keep C# and D3D11 for the next experiment.

The previously passing center-only measurement used a temporary compositor build with queue depth one and synchronized Present. Those settings match the project defaults. Run acceptance on the exact shipping executable and record its identity, per-pane minimum and median delivered rates, missing IDs, longest gap, and both center-focused and side-focused motion. Desktop update timestamps end before physical scanout.


## Implementation status

The verifier now gathers all three physical markers through one duplication session. Output visibility failures and observer loss yield an inconclusive result. Child logs use files, and the report includes binary hashes, producer adapter identity and per-pane output gaps. The verifier supports an observer-disabled control and an explicit producer GPU. See [benchmark controls](benchmarks/README.md).

The compositor handles three-frame bursts, retains whole-session timing distributions, and can sample GPU background and pane time. Cursor confinement uses indexed pane checks and Settings placement listens for window events. Layout editing reuses canvas items and samples drag motion while applying the final release coordinates. Session fallback keeps the saved profile and attempts independent cleanup steps after errors.

Offscreen validation covered capture selection with simulated frames, long-run timing, marker accounting, synthetic producer logs, Tk grid reuse, profile fallback, restoration failures and RTX timestamp queries. The isolated-adapter FPS test, real cursor latency, and game behavior still require the live workstation.
