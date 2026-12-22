# Native compositor benchmarks

The C++ and Rust programs are independent, timed Windows Graphics Capture and Direct3D 11 implementations. They use the same BGRA8 format, full-rate center capture, default side-pane capture, pane caches, and two-buffer flip-discard swap chain with maximum frame latency 1. The center rectangle is 640 Ãƒâ€” 360 in the live benchmark. The C++ program also supplies the changing test windows used by all three implementations.

## Build

The live tests need Windows 11 24H2 or later, three extended displays, and the .NET 10 SDK for the C# baseline. Build C++ with Zig 0.15.2 and build Rust with the standard Windows toolchain configured for Cargo. The benchmark on the development PC used Zig/Clang and Rust 1.100.1 on x86-64 Windows GNU targets.

```powershell
dotnet build Vrm.csproj -c Release
zig c++ -target x86_64-windows-gnu -std=c++20 -O3 -flto=thin -static benchmarks/cpp/main.cpp -o bin/VrmCpp.exe -ld3d11 -ldxgi -luser32 -lgdi32 -luuid
cargo build --manifest-path benchmarks/rust/Cargo.toml --release --locked
```

## Private window capture check

Run `dotnet run -c Release --project benchmarks/capture` in an interactive Windows session with Windows Graphics Capture and D3D11. The check presents solid colors to its own offscreen, nonactivating window. It reads back the production capture texture to check its pixels and dimensions before and after a grow and shrink, then keeps the closed HWND assigned until the renderer clears its texture and timestamp. It repeats with three source windows on the existing desktop topology.

## Run

Use the C# `--list` command to find the display IDs. On the development PC, 1 and 2 are the two source monitors and 3 is the 4K output. Start the two test windows, then run one projector within their 12-second lifetime. Both native programs take the output ID, center ID, side ID (0 for none), and run duration in seconds. All three projectors support **Ctrl+Alt+F12** to exit.

```powershell
Start-Process ./bin/VrmCpp.exe -ArgumentList '--producer 1 12'
Start-Process ./bin/VrmCpp.exe -ArgumentList '--producer 2 12'
# Run one projector. Restart the source windows between runs.
./bin/VrmCpp.exe 3 1 2 9
./benchmarks/rust/target/release/vrm-rust.exe 3 1 2 9
dotnet run --project Vrm.csproj -c Release --no-build -- --output 3 --source 1 --side 2 --size 640x360 --seconds 9
```

Use one short PresentMon session per live run to measure displayed presents and display cadence. Use the projector logs for center dequeue-to-Present timing. CPU usage in the reported comparison is the change in process processor time over 5.1 seconds after warm-up, expressed as a percentage of one logical core.

Run the separate 8K GPU test with the same RTX adapter selected in all three programs. It performs an identical clear and six texture copies per iteration using a 3776 Ãƒâ€” 2124 center and two 1600 Ãƒâ€” 900 side panes. It collects timing data from 384 iterations per process after warm-up. This test runs offscreen.

```powershell
./bin/VrmCpp.exe --gpu 3
./benchmarks/rust/target/release/vrm-rust.exe --gpu 3
dotnet run --project benchmarks/csharp/GpuProbe.csproj -c Release -- 'RTX 5090'
```

## Ryzen 7 9800X3D and RTX 5090 results

The live measurements below are medians of three runs per implementation, with run order rotated between rounds. The 8K GPU values are also medians of three runs.

| Implementation | Live CPU, one logical core | Live center p95 | Live center p99 | 8K submit p95 | 8K GPU p95 |
| --- | ---: | ---: | ---: | ---: | ---: |
| C++ | 6.12% | 0.274 ms | 0.332 ms | 3.2 Ã‚Âµs | 0.1368 ms |
| Rust | 7.65% | 0.270 ms | 0.353 ms | 2.1 Ã‚Âµs | 0.1365 ms |
| C# | 8.25% | 0.320 ms | 0.400 ms | 3.2 Ã‚Âµs | 0.1367 ms |

Separate PresentMon captures observed about 165 displayed updates per second for each implementation, with zero drops in each steady measurement window. The p95 from calling Present to display was approximately 5.95Ã¢â‚¬â€œ5.96 ms across the three builds.

The native programs cover the compositor and exit shortcut. Full VRM input routing is implemented in the C# application. The live tests use physical source monitors and synthetic changing windows. An 8K120 TV, virtual monitors, a running game, and input-to-photon measurement are the remaining production acceptance conditions.

## Per-monitor delivery test

### Recurring G7 FPS comparison

From the repository root on the RTX 5090 workstation, close VRM, start with just the 3840 Ãƒâ€” 2160 G7 active at 165 Hz, and run:

```powershell
.\bin\webcam\venv\Scripts\python.exe -Bu benchmarks/desktop/run_fps.py
```

The default is the six-monitor stress test. The runner builds the Release projector and producer and uses the normal session host with a private copy of the reference settings. Leave the desktop idle and allow about three minutes. Each of the six virtual displays needs its own installed adapter. The host restores the physical desktop after measurement.

| Workload | Fixed conditions | Measurement |
| --- | --- | --- |
| `--mode six` (default) | Three 35-second rounds, Left focused, borderless 4K165 Center, five 60 Hz sides, six uncapped tagged producers on RTX 5090, neutral head pose, 165 FPS goal following the active app, live wallpaper off | G7 desktop updates, five-second observer warm-up, 150 FPS Center floor and strict refresh scored separately |
| `--mode window` | Three 60-second rounds, Center/Center/Left focus, five moving windows, fixed neutral eye and 0.70 m screen width | Five projected surfaces sampled immediately before Present |
| `--mode monitor` | Three 60-second rounds, Center/Center/Left focus, five windowed producers, a 165 Hz Center and four 60 Hz sides, default render adapter | G7 desktop updates from the five-virtual-monitor workload |

Use `--mode all` to run all three sequentially. The checked-in [layout](desktop/window-fps-layout.json) sets the five common panes. The six-monitor run adds a 1920 Ãƒâ€” 1080 side at 60 Hz. Common side modes are 1080 Ãƒâ€” 1920, 1080 Ãƒâ€” 1080, 1920 Ãƒâ€” 1080 and 1080 Ãƒâ€” 1080. Compare the same workload and focus. All three measurements end before physical panel scanout.

Use median FPS for sustained delivery, minimum FPS for dips, and skipped IDs and longest gaps for pacing. At 60 Hz, a side pane cannot show every ID from a producer running at 165 presents/s. Observer losses or invalid markers limit strict comparisons. The six-monitor floor counts distinct observed Center IDs in each complete interval. A clean interval below 150 proves a floor miss even if the observer coalesces updates elsewhere. A passing floor can coexist with inconclusive strict delivery. The six-monitor exit code reflects the floor, while the other workloads score strict delivery. Keep below-target and inconclusive runs with their labels.

Each run prints its `bin/measurements/fps-standard-*` directory and the deltas against [the reference measurements](desktop/fps-reference.json). It saves session and verifier logs, build hashes, a settings fingerprint, and raw CSVs for Window mode. To repeat the comparison without using the display:

```powershell
.\bin\webcam\venv\Scripts\python.exe benchmarks/desktop/compare_fps.py <run-folder>
```

### Paired six-monitor builds

Keep two complete Release output directories with their respective `Vrm.exe`, `Vrm.dll`, dependencies and runtime configuration. For each commit or working tree, build its output with `dotnet build Vrm.csproj -c Release -o <separate-directory>`. From the shared benchmark checkout, run:

```powershell
.\bin\webcam\venv\Scripts\python.exe -Bu benchmarks/desktop/run_fps.py --baseline <baseline-directory>/Vrm.exe --candidate <candidate-directory>/Vrm.exe --pairs 4
```

Each pair has one complete 35-second Left-focused six-monitor round per build, with five seconds of observer warm-up in each arm and desktop restoration between arms. The starting build alternates each pair. Four pairs give two baseline-first and two candidate-first comparisons. The launcher uses one producer build throughout, verifies the loaded executable and DLL hashes for each arm, and checks the workstation fingerprint before each launch. The standard single-build command still runs its original three rounds.

The summary reports candidate minus baseline for median FPS per monitor, minimum Center FPS, and p50/p95 source Present-to-desktop latency. The range and sample standard deviation describe variation across paired differences. The floor and strict-refresh verdicts appear separately. Coalesced observer updates can reduce observed counts. Pairs with incomplete coverage or invalid/unread markers are excluded from aggregate deltas. The exit code retains failures from either build's verifier. Each arm keeps its verifier and projector logs; `python benchmarks/desktop/paired_fps.py <run-folder>` replays the paired summary from `pairs.json`.

Add `--profile-center-selection` for a six-monitor standard run or for a pair of builds that both implement the Center selection counters. The trace records successful source presents, capture dequeues and selection decisions, successful projector submissions, and the observer's scored windows on the same Windows performance counter. Run `python benchmarks/desktop/center_selection.py <run-folder>` to compare the stages within each clean window below 150 FPS. For paired runs, pass an individual arm's folder. Use `--floor` to inspect a different threshold without changing benchmark scoring.

### Five projected windows on one physical display

Start `.\Start-VrmWebcam.ps1 -WindowMode` with one main desktop and four unassigned app zones on the 165 Hz output. In a second PowerShell window at the repository root, run the following commands.

```powershell
dotnet build benchmarks/desktop/DesktopMotion.csproj -c Release
.\bin\webcam\venv\Scripts\python.exe -Bu benchmarks/desktop/verify_zones.py --seconds 60 --rounds 3
```

The test places a tagged D3D11 window at the center of the physical desktop and assigns four more tagged windows to the app zones. It holds head pose, pauses camera auto-hide, checks projector coverage and reads one pixel per zone from the composed D3D11 backbuffer immediately before Present. The readback ring runs only while the verifier owns its shared mapping. Desktop Duplication sees the underlying desktop because Windows excludes the projector from capture.

The verifier records timestamped marker colors and producer logs under `bin/measurements/window-zones-*`. A passing run requires every full one-second interval to reach the configured rate within one ID/s, with the requested foreground, valid markers and zero skips or GPU readback misses. Pre-Present results measure composition. Physical scanout requires a separate observer. [Workstation results](../PERFORMANCE-REVIEW.md)

### Virtual display sources

Run the following from the project root. Use the current Windows display number for the center pane and keep the moving bar visible. The benchmark creates a Direct3D flip-model window on the source monitor and reports successful source presents per second. VRM logs center capture callbacks and distinct center capture timestamps submitted in successful projector presents. Neither timestamp counter measures physical photons.

```powershell
dotnet run --project benchmarks/desktop/DesktopMotion.csproj -c Release -- 12 30
```

For a driver-only control, use the same Windows topology with VRM closed and the source monitor still enabled. Compare one and three active outputs while holding resolution and source refresh constant. The Windows-reported Hz is the configured timing.


The tracked workspace verifier runs a producer on each enabled pane in the saved layout and reads their frame IDs in one physical-output Desktop Duplication session. Side numbers in the report follow the source order printed by the launcher. Each side is evaluated at its own Windows refresh rate. Auto-hide pauses for the measurement. Capture loss, unread staging data, and obscured markers make a measurement inconclusive. Each child writes to its own temporary log. The verifier reports executable hashes and the source renderer adapter identity. The compositor adapter identity is in the projector log.

Set `VRM_BENCH_BORDERLESS_CENTER=1` for a borderless center producer that covers its Windows display. Leave it unset for the windowed control. On supported Windows builds, `VRM_BENCH_LIMIT_SIDE_CAPTURE=1` opts into an experimental side capture interval for the tracked projector. Compare physical frame IDs with the same workload and verify the reported center rate after changing the primary display.

For a controlled run through the normal launcher, set `VRM_BENCH_SOURCE_ONLY=1` to measure the moving producers with the physical-output observer disabled. Clear it for the output test. Set `VRM_BENCH_RENDER_ADAPTER=RTX 5090` to explicitly render the producers on that GPU. The default uses the adapter owning each virtual display. The observer always uses the adapter owning the sampled display.

For a steady-state Monitor mode comparison, set `VRM_BENCH_BORDERLESS_CENTER=1`, `VRM_BENCH_SOURCE_FPS_LIMIT=60` and `VRM_BENCH_OBSERVER_WARMUP=1`. The source cap applies to the windowed test producers, and the observer runs for five seconds before scoring. Set `VRM_PROFILE_SCHEDULING=1` to log CPU time waiting for a DXGI presentation slot and dequeuing and submitting capture copies. Monitor mode defaults to a presentation queue depth of two with six or more virtual monitors on a 150 Hz or faster output. Set `VRM_BENCH_DOUBLE_PRESENT_QUEUE=0` to use one queued present as a control. Set `VRM_BENCH_SIDE_CAPTURE_60=1` or `VRM_BENCH_STAGGER_SIDES=1` separately to compare the two experimental side-capture policies.

Set `VRM_PROFILE_GPU=1` to sample GPU time for the background and pane draws about once per second. Compare black, picture and live wallpaper in separate runs at the same output resolution. Results appear at projector shutdown. Whole-run CPU timing summaries use approximate percentiles with 1% bucket spacing and report the exact longest interval and its elapsed time.

## D3D11 device removal checks

On a D3D12-capable Windows GPU, run the six-window check from the repository root.

```powershell
dotnet run --project benchmarks/capture/CaptureChecks.csproj -c Release -- --device-removal
```

To exercise Monitor mode, start with six distinct virtual source displays already active. Pass the physical output name first, followed by the six virtual source names reported by the session host. The following names are from the November 30 G7 run. Windows can assign different names on another machine.

```powershell
dotnet run --project benchmarks/capture/CaptureChecks.csproj -c Release -- --monitor-device-removal '\\.\DISPLAY1' '\\.\DISPLAY94' '\\.\DISPLAY97' '\\.\DISPLAY100' '\\.\DISPLAY115' '\\.\DISPLAY118' '\\.\DISPLAY121'
```

The check briefly displays a 64 Ãƒâ€” 64 color marker on each virtual desktop. It runs the production monitor capture and composition loop on a process-local D3D11-on-12 device, reads all six colors from the composed window using an independent capture device, and calls `ID3D12Device5.RemoveDevice` on the test renderer. Recovery uses the production native D3D11 device factory. Every pane must return its changed color after the swap chain and capture pools reopen.


### Marker placement and dip diagnosis

The six-display producer holds its requested bounds through later location/size events, because its witness marker is positioned relative to that origin. Raw producer and observer logs are retained beside the projector log under a `*-children/round-*` directory. A missing marker is a coverage failure even when Center meets its FPS floor; such rounds are excluded from aggregate comparisons.

`center_selection.py` reports clipped renderer capture/slot waits for the lowest output interval. When exact DXGI present/refresh matches exist, it reports their interval separately from desktop-duplication timing. A long observer gap alone does not establish an equally long renderer or panel stall. Keep profiled diagnostics separate from unprofiled comparisons.


### Long-session reliability soak

Run `python benchmarks/desktop/run_fps.py --mode six --soak-minutes 15` with the normal 4K165 reference setup. Durations of 15?30 minutes are accepted. Six equal workload rounds alternate Center and Left focus, with 10-second producer-free idle pauses. Warmup, startup and pauses add to the requested measurement time. The session host restores the desktop at the end. `resources.jsonl` records sampled child-process memory, handles, threads and cumulative CPU time. The duration-adjusted watchdog bounds the run. Soaks are separate from paired/profiled comparisons and are not scored against the short-run reference. A clean shutdown does not imply the FPS floor passed.
