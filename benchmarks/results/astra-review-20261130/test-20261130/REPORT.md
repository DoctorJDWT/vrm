# VRM bounded offscreen measurements — 2026-11-30

These are current-working-tree observations under workstation contention, not before/after optimization claims. No production or existing benchmark source was edited. No display configuration, driver, camera, or user process was changed. Measurements ran sequentially.

## Reproduce and evidence

From `D:/Projects/General/VRM` run:

```powershell
.\bin\webcam\venv\Scripts\python.exe -B benchmarks/results/astra-review-20261130/test-20261130/run.py
```

The runner overwrites its own logs on repeat; copy the result folder first if preserving this evidence. `commands.json` records each exact argv array, cwd, UTC start, wall time, deadline, and exit status. All subprocess output is preserved in named `.log` files. `source-hashes-*.json`, `head.log`, `git-*.log`, and `gpu-binary-sha256.txt` identify source/binary state. `source-snapshot` preserves key measured sources as text, avoiding accidental compilation by other projects. The raw logs are the complete output produced by the existing benchmarks; neither benchmark exports individual timing samples, so individual sample distributions cannot be reconstructed from these logs.

Environment: Windows 11 Pro 10.0.26300, AMD Ryzen 7 9800X3D (8 cores / 16 logical processors), approximately 61.7 GiB visible memory, NVIDIA RTX 5090 driver 616.64, .NET SDK 10.0.403, .NET runtime 8.0.27 for GpuProbe. Detector replay uses OpenCV 5.0.0 and NumPy 2.4.6. Full environment is in `hardware.log` and `dotnet-info.log`. Cargo, rustc and Zig were not found on PATH (nor Cargo/rustc in the checked standard user installation); the hardware command's exit 1 reflects missing tool discovery, not failed hardware queries. C++ and Rust probes were not rebuilt or run.

The working tree was already substantially dirty at HEAD `2d9ab154385bc7b12865f37a9dfdaee17d226fbb`, with concurrent review/edit/build work authorized elsewhere. Process snapshots show Unity, Discord, T3, browsers and other resident applications. CPU columns are cumulative process CPU seconds, not instantaneous utilization. GPU snapshots immediately before runs show 30%, 22%, and 21% utilization, P0, 56–58 C and roughly 8.2–8.3 GiB allocated. These snapshots cannot attribute contention to particular applications or establish in-run GPU utilization. They establish that an idle benchmark environment was not obtained.

## Existing C# offscreen GPU probe

Built Release with `dotnet build benchmarks/csharp/GpuProbe.csproj -c Release --artifacts-path <this-folder>/artifacts`; build succeeded with zero warnings/errors. Invoked `dotnet <this-folder>/artifacts/bin/GpuProbe/release/GpuProbe.dll "RTX 5090"` three separate times, each bounded to 45 seconds. All exited 0. Build and each run have separate logs.

Workload: 7680×4320 BGRA8 render target, 3776×2124 center and two 1600×900 panes; three source-to-cache copies, one clear, three cache-to-output copies per iteration. Fourteen batches of 32, first two batches excluded; 384 measured CPU submissions and GPU timestamp intervals per process. This excludes real capture, projection shaders, Present, compositor and scanout, and must not be interpreted as application FPS or input latency.

| Run | CPU p50 / p95 / p99, µs | GPU p50 / p95 / p99, ms |
|---|---|---|
| 1 | 0.5 / 4.6 / 10.1 | 0.1370 / 0.1605 / 0.1665 |
| 2 | 0.5 / 7.9 / 22.9 | 0.1366 / 0.1593 / 0.1659 |
| 3 | 0.5 / 6.4 / 14.4 | 0.1372 / 0.1607 / 0.1651 |

Median across the three per-run p95 values: CPU submission 6.4 µs; GPU 0.1605 ms. This is not a pooled p95. CPU timing output has 0.1 µs rounding resolution. Historical README values were collected with different workstation conditions; no regression or speedup is inferred.

## Existing recorded-frame detector comparison

`roll_replay.py` imports and calls the existing `benchmarks/camera/verify_temporal.py:compare_roll` function three times in one process. It uses the existing temporary fixture cache read-only, verifies all five fixture SHA-256 values and the YuNet model SHA-256, and sets OpenCV threads to one. It does not execute the full temporal qualification or its gesture project build. A 180-second deadline bounds the complete replay subprocess.

Each repetition processes 1,615 first-performer frames, 1,604 second-performer frames, 325 hand-negative frames, and 325 cropped-wall negative frames. Upright detection and production roll-recovery sampling alternate execution order on each identical 320×240 decoded frame. Times exclude decoding/resizing; negative warm-up is excluded. There is no explicit discarded timing warm-up for the positive sequences. Three repetitions therefore contain 11,607 scored frames and 23,214 detector timing observations. See `roll-replay.log` for all per-recording counts, means and p50/p95 timings. OpenCV emits a warning that preferable targets are not supported by its new graph engine; retain that caveat when comparing environments.

Replay completed in 92.35 seconds, exit 0. Every repetition had identical detections: first performer upright/recovery 1479/1597 of 1615; second 1567/1587 of 1604; both negatives 0/0 of 325. Held-out tilt eye midpoints inside the annotated region were 27/50 upright and 49/50 recovery in every repetition.

| Repetition | First performer upright / recovery mean, ms | First performer recovery p95, ms | Second performer upright / recovery mean, ms | Second performer recovery p95, ms |
|---|---|---|---|---|
| 1 | 3.426 / 3.493 | 4.404 | 3.308 / 3.346 | 4.292 |
| 2 | 3.242 / 3.274 | 4.189 | 3.324 / 3.352 | 4.278 |
| 3 | 3.190 / 3.210 | 4.150 | 3.217 / 3.223 | 4.152 |

The recovery-minus-upright mean detector cost ranged from +0.020 to +0.067 ms for the first performer and +0.006 to +0.038 ms for the second. These compare two detector paths on identical input within each repetition, not two repository revisions. Input coverage is narrow and does not establish live camera accuracy or population false-positive rates. Start/end hashes found no changes in measured benchmark or production Python sources; `prototypes/webcam/test_layout_editor.py` changed during the measurement window. The GPU DLL SHA-256 is `6a05dd514a5c8549bb8c046fc4789ceea9d38987ac87767acf397ec105fcce5b`.

## Unmeasured and follow-up protocol

Live six-monitor/window/monitor standards were deliberately not run: they launch visible producers, control focus/session state and may rebuild/change desktop topology. The current machine already has a 4K165 physical output and six virtual adapters with active modes. A clean one-display initial condition and exclusive workstation use were not established. This is a controlled-run prerequisite, not lack of GPU hardware. No physical display topology changes were attempted. Camera input, gesture end-to-end latency, game FPS, scanout/input-to-photon, and device-removal behavior remain unmeasured here.

After all agents finish, freeze baseline and candidate source states, build complete Release outputs into separate directories, record all executable/DLL/settings/producer hashes, and hold GPU/driver/power settings, resolution, refresh, pane geometry, focus and camera/wallpaper behavior fixed. Stop concurrent builds and obtain an agreed idle desktop interval. Use at least four alternating baseline/candidate pairs through the documented `run_fps.py --baseline ... --candidate ... --pairs 4` protocol; preserve failed/inconclusive arms and all observer loss labels. Report paired per-monitor median FPS, Center minimum FPS, longest gaps and source-to-desktop p50/p95 latency with range/sample SD. Score the 150 FPS floor separately from strict refresh delivery.

Keep cold startup separate from sustained operation: the review documents a recurring approximately 29-second hitch, so do not hide it inside warm-up. Retain cold three-round standards and add a separately labeled sustained run. For offscreen probes, use identical binaries/workloads and alternate order for at least three repetitions per implementation under stable load; compare per-run distributions, not old README numbers. Repeat the recorded-frame comparison against immutable baseline/candidate Python source snapshots with the same model/fixture hashes, OpenCV build/thread count and execution order. Physical latency still requires an independent optical measurement.
