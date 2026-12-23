using System.Diagnostics;
using System.IO.MemoryMappedFiles;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;
using Vortice.Direct3D;
using Vortice.Direct3D11;
using Vortice.DXGI;
using Color4 = Vortice.Mathematics.Color4;
using Windows.Graphics.Capture;

namespace Vrm;

internal sealed record ProjectionPose(float[] Panes, System.Numerics.Vector4 Viewer)
{
    internal static ProjectionPose Select(ProjectionPose? previous, ref float[] buffer, System.Numerics.Vector4 viewer)
    {
        if (previous != null && buffer.AsSpan().SequenceEqual(previous.Panes))
            return previous.Viewer == viewer ? previous : new(previous.Panes, viewer);
        var next = new ProjectionPose(buffer, viewer);
        buffer = new float[buffer.Length];
        return next;
    }
}

internal sealed class PoseMailbox
{
    private readonly object gate = new();
    private ProjectionPose? current;
    private float[] pending = [];
    private System.Numerics.Vector4 viewer;
    private bool dirty;

    public bool Publish(ref float[] sample, System.Numerics.Vector4 nextViewer)
    {
        lock (gate)
        {
            if (!dirty && current != null && current.Viewer == nextViewer && sample.AsSpan().SequenceEqual(current.Panes))
                return false;
            if (pending.Length != sample.Length) pending = new float[sample.Length];
            (sample, pending) = (pending, sample);
            viewer = nextViewer;
            dirty = true;
            return true;
        }
    }

    public ProjectionPose? Read()
    {
        lock (gate)
        {
            if (dirty) current = ProjectionPose.Select(current, ref pending, viewer);
            dirty = false;
            return current;
        }
    }
}

internal sealed class DisplayUnavailableException : Exception
{
    public bool LayoutChanged { get; }
    public DisplayUnavailableException(string message, bool layoutChanged = false) : base(message) =>
        LayoutChanged = layoutChanged;
    public DisplayUnavailableException(int removalReason, Exception? operation)
        : base($"D3D11 device removed (0x{removalReason:X8}).", operation) => HResult = removalReason;
}

internal sealed class ProjectionRenderer(ProjectedWindows? zones, Func<int> readPerformanceSettings,
    int workspaceHostPid) : IDisposable
{
    private readonly AutoResetEvent changed = new(false);
    private readonly List<PaneCapture> panes = [];
    private readonly GpuFailureTrace trace = new();
    private readonly TimingHistogram centerSubmitDelay = new();
    private readonly TimingHistogram presentIntervals = new();
    private readonly TimingHistogram submitTimes = new();
    private int presents;
    private int centerPresents;
    private int lastCenterFrame;
    private TimeSpan? lastCenterTimestamp;
    private long lastPresent;
    private int performanceStatus;
    public int PerformanceStatus => Volatile.Read(ref performanceStatus);

    [DllImport("user32.dll")]
    private static extern nint GetForegroundWindow();

    [DllImport("user32.dll")]
    private static extern uint GetWindowThreadProcessId(nint window, out uint processId);

    public void Run(nint window, Size size, string display, IReadOnlyList<PaneLayout> layouts, int seconds,
        CancellationToken stop, bool tracked, SplitPointer? pointer, Func<bool> fpsVisible, Func<string?> cameraHideHint,
        Func<ProjectionPose?> readPose, Func<bool> trackerEnded, Func<bool> displayChanged, Action firstPresent,
        Func<IDXGIAdapter1, (ID3D11Device, ID3D11DeviceContext)>? createDevice = null)
    {
        if (!GraphicsCaptureSession.IsSupported())
            throw new InvalidOperationException("Windows Graphics Capture is unavailable.");
        using var factory = DXGI.CreateDXGIFactory1<IDXGIFactory2>();
        using var adapter = FindOutputAdapter(factory, display);
        var adapterInfo = adapter.Description1;
        trace.Adapter = adapterInfo.Description;
        trace.AdapterLuid = adapterInfo.Luid;
        var (device, context) = (createDevice ?? CreateDevice)(adapter);
        using var ownedDevice = device;
        using var ownedContext = context;
        try
        {
            RenderFrames(window, size, display, layouts, seconds, stop, tracked, pointer, fpsVisible, cameraHideHint,
                readPose, trackerEnded, displayChanged, firstPresent, factory, device, context, adapter);
        }
        catch (Exception error)
        {
            var reason = device.DeviceRemovedReason;
            if (reason.Failure)
            {
                trace.SampleCounters(presents, centerPresents, panes);
                trace.Save(reason.Code, error, size, display, layouts.Count, zones != null, panes);
                if (error is not DisplayUnavailableException)
                    throw new DisplayUnavailableException(reason.Code, error);
            }
            throw;
        }
        finally
        {
            // D3D11 defers destruction. Release the old flip-model swap chain before creating another for this HWND.
            context.ClearState();
            context.Flush();
        }
    }

    private static (ID3D11Device, ID3D11DeviceContext) CreateDevice(IDXGIAdapter1 adapter)
    {
        D3D11.D3D11CreateDevice(adapter, DriverType.Unknown, DeviceCreationFlags.BgraSupport,
            [FeatureLevel.Level_11_0], out ID3D11Device device, out ID3D11DeviceContext context).CheckError();
        return (device, context);
    }

    private void RenderFrames(nint window, Size size, string display, IReadOnlyList<PaneLayout> layouts, int seconds,
        CancellationToken stop, bool tracked, SplitPointer? pointer, Func<bool> fpsVisible, Func<string?> cameraHideHint,
        Func<ProjectionPose?> readPose, Func<bool> trackerEnded, Func<bool> displayChanged, Action firstPresent,
        IDXGIFactory2 factory, ID3D11Device device, ID3D11DeviceContext context, IDXGIAdapter1 adapter)
    {
        using var captureDevice = CaptureInterop.CreateWinRtDevice(device);
        bool mirrorsOutput = layouts[0].Screen.DeviceName == display;
        var signals = DisplaySignals.Read();
        if (Environment.GetEnvironmentVariable("VRM_SDR_SOURCES") is { Length: > 0 } managed &&
            DisplaySignals.EnsureSdr(layouts.Select(p => p.Screen.DeviceName)
                .Where(name => name != display).Intersect(managed.Split(','), StringComparer.OrdinalIgnoreCase), signals))
            throw new DisplayUnavailableException("Virtual desktop color mode changed to SDR.");
        var outputSignal = signals.GetValueOrDefault(display);
        bool eightKOutput = (long)size.Width * size.Height >= 7680L * 4320;
        bool doubleQueue = Environment.GetEnvironmentVariable("VRM_BENCH_DOUBLE_PRESENT_QUEUE") switch
        {
            "1" => true,
            "0" => false,
            // A second queued present absorbs a late refresh on large high-refresh virtual layouts.
            _ => tracked && zones == null && !mirrorsOutput && layouts.Count >= 6 && outputSignal?.RefreshHz >= 150
        };
        uint frameLatency = doubleQueue ? 2u : 1u;
        var description = new SwapChainDescription1
        {
            Width = (uint)size.Width,
            Height = (uint)size.Height,
            Format = Format.B8G8R8A8_UNorm,
            SampleDescription = new(1, 0),
            BufferUsage = zones == null ? Usage.RenderTargetOutput : Usage.RenderTargetOutput | Usage.ShaderInput,
            BufferCount = Environment.GetEnvironmentVariable("VRM_BENCH_TRIPLE_BUFFER") == "1" ? 3u : frameLatency + 1,
            Scaling = Scaling.None,
            SwapEffect = SwapEffect.FlipDiscard,
            AlphaMode = AlphaMode.Ignore,
            Flags = SwapChainFlags.FrameLatencyWaitableObject
        };
        using var swapChain = factory.CreateSwapChainForHwnd(device, window, description);
        using var queue = swapChain.QueryInterface<IDXGISwapChain2>();
        queue.MaximumFrameLatency = frameLatency;
        trace.QueueLimit = frameLatency;
        Console.WriteLine($"Presentation queue depth: {frameLatency}.");
        using var ready = new DxgiWaitHandle(queue.FrameLatencyWaitableObject);
        factory.MakeWindowAssociation(window, WindowAssociationFlags.IgnoreAltEnter).CheckError();
        using var backBuffer = swapChain.GetBuffer<ID3D11Texture2D>(0);
        using var target = device.CreateRenderTargetView(backBuffer);
        using var background = tracked ? new WorkspaceBackground(device, size, Signal) : null;
        TideVault? tideVault = null;
        using var liveBackground = tracked && Environment.GetEnvironmentVariable("VRM_WALLPAPER_WINDOW") is { Length: > 0 } title
            ? new WallpaperWindow(title, captureDevice, device, Signal) : null;
        // The projector swap chain contains SDR pixels. Capture advanced-color
        // desktops as float so highlights survive until their source white is applied.
        var whiteScales = layouts.Select(layout => tracked &&
            signals.GetValueOrDefault(layout.Screen.DeviceName) is { AdvancedColorEnabled: true } source
                ? source.SdrWhiteScale : 0f).ToArray();
        int poseValues = layouts.Count * PaneScaler.PoseValuesPerPane;
        using var scaler = tracked || layouts.Any(pane => pane.Scales)
            ? new PaneScaler(device, layouts.Count, whiteScales) : null;
        using var cameraNotice = tracked ? new CameraHideNotice() : null;
        using var handSprite = zones != null ? new HandPointerSprite() : null;
        using var desktopDrag = zones != null ? new WallpaperWindow(null, captureDevice, device, Signal) : null;
        bool interactiveVirtualLayout = (layouts.Count == 3 || (tracked && layouts.Count > 1)) && !mirrorsOutput;
        bool virtualMonitors = zones == null && tracked && interactiveVirtualLayout;
        bool cropWallpaper = virtualMonitors && eightKOutput && Environment.GetEnvironmentVariable("VRM_BENCH_CROP_WALLPAPER") == "1";
        bool profileCenter = virtualMonitors && Environment.GetEnvironmentVariable("VRM_PROFILE_CENTER_SELECTION") == "1";
        var centerSubmitTrace = profileCenter ? new List<(long Qpc, int Sequence)>(32768) : null;
        var markerTrace = profileCenter ? new List<(int Id, long Submit)>(32768) : null;
        var waitTrace = profileCenter ? new List<(bool Slot, long Start, long End, int Wake, bool Pending)>(65536) : null;
        var presentationTrace = profileCenter ? new List<(long Submit, uint Last, FrameStatistics Stats, long Sample, int Status)>(32768) : null;
        int lastTracedCenterFrame = 0;
        bool capSideCapture = virtualMonitors && Environment.GetEnvironmentVariable("VRM_BENCH_SIDE_CAPTURE_60") == "1";
        bool staggerSides = virtualMonitors && Environment.GetEnvironmentVariable("VRM_BENCH_STAGGER_SIDES") == "1";
        bool profileScheduling = Environment.GetEnvironmentVariable("VRM_PROFILE_SCHEDULING") == "1";
        var slotWait = profileScheduling ? new TimingHistogram() : null;
        var captureWork = profileScheduling ? new TimingHistogram() : null;
        var pacing = virtualMonitors ? new CenterFramePacing() : null;
        var paneDue = virtualMonitors ? new long[layouts.Count] : null;
        var panePeriods = virtualMonitors ? new long[layouts.Count] : null;
        using var workspaceReady = tracked && Environment.GetEnvironmentVariable("VRM_WORKSPACE_READY_EVENT") is string readyEvent
            ? EventWaitHandle.OpenExisting(readyEvent) : null;
        bool workspaceReadySignaled = false;
        using var progressMap = tracked && Environment.GetEnvironmentVariable("VRM_PROGRESS_MAP") is { Length: > 0 } mapName
            ? MemoryMappedFile.OpenExisting(mapName) : null;
        using var heartbeat = progressMap?.CreateViewAccessor(0, 24);
        void ReportProgress(int frames, bool idle)
        {
            if (heartbeat == null) return;
            heartbeat.Write(8, frames);
            heartbeat.Write(12, trace.SlotTimeouts);
            heartbeat.Write(16, idle ? 1 : 0);
            heartbeat.Write(0, Stopwatch.GetTimestamp());
        }
        WaitHandle[] captureSignals = [stop.WaitHandle, changed];
        WaitHandle[] presentSignals = [stop.WaitHandle, ready];
        var elapsed = new Stopwatch();
        long workerAllocationStart = 0;
        int collectionsStart = 0;
        var refresh = outputSignal?.RefreshHz;
        int outputFps = (int)Math.Round(refresh ?? 360);
        var availableFps = pacing == null ? null : layouts.Select(layout =>
        {
            double sourceRefresh = signals.GetValueOrDefault(layout.Screen.DeviceName)?.RefreshHz ?? refresh ?? 360;
            return (int)Math.Round(Math.Min(refresh ?? sourceRefresh, sourceRefresh));
        }).ToArray();
        var counters = new List<PaneFrameCounter>();
        var windows = new List<WallpaperWindow>();
        MotionProbe? probe = null;
        ZoneFrameProbe? zoneProbe = null;
        string motionEvent = @"Local\VRMDesktopMotion-" + layouts[0].Screen.DeviceName.Split("DISPLAY")[^1];
        TimeSpan? outputInterval = refresh is double hz ? TimeSpan.FromSeconds(1 / hz) : null;
        using var desktop = zones == null ? null : new PaneCapture(layouts[0],captureDevice,device,Signal,
            outputInterval,captureCursor:false,tracked:true, smoothCenter:true, captureScRgb: whiteScales[0] > 0);
        desktop?.Start();
        for (int index = 0; index < (zones == null ? layouts.Count : 1); index++)
            if (whiteScales[index] > 0)
                Console.WriteLine($"Converting {layouts[index].Screen.DeviceName} from scRGB to SDR at {whiteScales[index] * 80:0} nits reference white.");
        Console.WriteLine($"Projecting {size.Width} × {size.Height} on {display} via {trace.Adapter} (LUID {trace.AdapterLuid}).");
        using var gpuTimes = Environment.GetEnvironmentVariable("VRM_PROFILE_GPU") == "1" ? new GpuPassTimer(device) : null;
        try
        {
            foreach (var layout in layouts)
            {
                if (zones != null)
                {
                    windows.Add(new WallpaperWindow(null, captureDevice, device, Signal));
                    counters.Add(new PaneFrameCounter(device, refresh));
                    continue;
                }
                Console.WriteLine($"Capture {layout.Screen.DeviceName}: {layout.Source} -> {layout.Destination}.");
                var sourceHz = signals.GetValueOrDefault(layout.Screen.DeviceName)?.RefreshHz;
                TimeSpan? sideInterval = null;
                if (panes.Count > 0 && capSideCapture)
                    sideInterval = TimeSpan.FromSeconds(1 / 60d);
                else if (tracked && interactiveVirtualLayout && panes.Count > 0 && refresh is > 0 && sourceHz is > 0 &&
                    Environment.GetEnvironmentVariable("VRM_BENCH_LIMIT_SIDE_CAPTURE") == "1")
                {
                    // Leave headroom for real source frames. At 165/60 this requests every
                    // other output tick, preventing a 165 FPS side from consuming every tick.
                    int ticks = (int)Math.Floor(refresh.Value / sourceHz.Value);
                    if (ticks >= 2) sideInterval = TimeSpan.FromSeconds((ticks - .1) / refresh.Value);
                }
                // Avoid producing redundant side captures at the faster physical cadence on 8K outputs.
                else if (virtualMonitors && eightKOutput && panes.Count > 0 && refresh is > 0 && sourceHz is > 0 && sourceHz < refresh)
                    sideInterval = TimeSpan.FromSeconds(1 / sourceHz.Value);
                PaneCapture pane;
                for (int attempt = 0; ; attempt++)
                {
                    try
                    {
                        pane = new PaneCapture(layout, captureDevice, device, Signal,
                            panes.Count == 0 || interactiveVirtualLayout ? outputInterval : null,
                            captureCursor: !mirrorsOutput, tracked: tracked,
                            // At 8K, retaining an older capture reduces the number of new game frames delivered.
                            smoothCenter: tracked && panes.Count == 0 && !(virtualMonitors && eightKOutput) && refresh is double outputHz &&
                                sourceHz is double centerHz && Math.Abs(outputHz-centerHz) < 0.5,
                            sideInterval: sideInterval, captureScRgb: whiteScales[panes.Count] > 0, profileSelection: profileCenter && panes.Count == 0,
                            allowCaptureLead: virtualMonitors && panes.Count == 0,
                            singleBuffer: virtualMonitors && panes.Count > 0 && Environment.GetEnvironmentVariable("VRM_BENCH_SINGLE_SIDE_BUFFER") == "1");
                        break;
                    }
                    catch (Exception error) when (interactiveVirtualLayout && attempt < 4 &&
                                                  error.HResult == unchecked((int)0x80070057))
                    {
                        Console.Error.WriteLine($"Retrying capture initialization on {layout.Screen.DeviceName}: {error.Message}");
                        if (stop.WaitHandle.WaitOne(250 * (attempt + 1))) return;
                    }
                }
                panes.Add(pane);
                if (tracked)
                {
                    var counter = new PaneFrameCounter(device, signals.GetValueOrDefault(layout.Screen.DeviceName)?.RefreshHz);
                    counters.Add(counter);
                    counter.Refresh(context, 0);
                }
                pane.Start();
            }
            float[]? drawnPose = null;
            float[]? displayedPose = null, drawnGestureScales = null;
            WindowGestures.Pointer? drawnHandPointer = null;
            ProjectedWindows.DragPreview? drawnDrag = null;
            workerAllocationStart = GC.GetAllocatedBytesForCurrentThread();
            collectionsStart = GC.CollectionCount(0);
            elapsed.Start();
            double counterTime = 0;
            TimeSpan nextDisplayCheck = TimeSpan.Zero;
            int reportArrivals = 0;
            int staleIntervals = 0;
            TimeSpan? previousCapture = null;
            double reportTime = 0;
            int reportCenter = 0, reportPresents = 0;
            CenterSelectionSnapshot previousSelection = profileCenter ? CenterSelectionSnapshot.Read(panes[0]) : default;
            var previousPaneFrames = pacing == null ? null : new int[panes.Count];
            var sideRates = pacing == null ? null : new double[panes.Count - 1];
            int priority = 0, priorityPresents = 0, reportPriorityPresents = 0, reportPriorityArrivals = 0;
            TimeSpan? priorityTimestamp = null;
            TimeSpan nextFocusCheck = TimeSpan.Zero;
            bool priorityChanged = false;
            int appliedPriority = -1, appliedSideRate = -1;
            int appliedCenterGoal = -1;
            bool pending = true;
            var pressure = new CommitPressure();
            int appliedPressure = 0, rotation = 0;
            bool slotAvailable = false;
            bool drawnHidden = false;
            string? drawnCameraHint = null;
            bool drawnFps = tracked;
            const double transitionSeconds = .4;
            double progress = 0, transitionStart = 0, startProgress = 0, drawnProgress = 0;
            float[] animatedPose = new float[poseValues];
            bool started = zones != null && mirrorsOutput;
            while (!stop.IsCancellationRequested)
            {
                trace.Stage = "display-check";
                heartbeat?.Write(20, 0);
                TimeSpan nowElapsed = elapsed.Elapsed;
                if (pacing != null)
                {
                    int settings = readPerformanceSettings();
                    int requested = settings & 0xffff;
                    bool follow = requested > 0 && (settings & 0x10000) != 0;
                    int selected = follow ? priority : 0;
                    if (follow && nowElapsed >= nextFocusCheck)
                    {
                        nint foreground = GetForegroundWindow();
                        GetWindowThreadProcessId(foreground, out uint foregroundPid);
                        // Opening a VRM menu should preserve the app priority it is showing.
                        if (foreground != 0 && foregroundPid != workspaceHostPid && foregroundPid != Environment.ProcessId)
                        {
                            selected = 0;
                            string active = Screen.FromHandle(foreground).DeviceName;
                            for (int i = 1; i < panes.Count; i++)
                                if (panes[i].Layout.Screen.DeviceName == active) { selected = i; break; }
                        }
                        nextFocusCheck = nowElapsed + TimeSpan.FromMilliseconds(200);
                    }
                    if (selected != priority)
                    {
                        priority = selected;
                        priorityChanged = true;
                        priorityTimestamp = null;
                        pacing.SetGoal(0);
                        Console.WriteLine($"FPS priority display: {panes[priority].Layout.Screen.DeviceName}.");
                    }
                    int goal = requested == 0 ? 0 : priority == 0
                        ? Math.Min(requested, availableFps![0]) : availableFps![priority];
                    int status = ((priority + 1) << 16) | goal;
                    if (performanceStatus != status)
                    {
                        Volatile.Write(ref performanceStatus, status);
                        Projector.SetWindowProperty(window, Projector.PerformanceStatusProperty, status);
                    }
                    if (pacing.Goal != goal)
                    {
                        pacing.SetGoal(goal);
                        Console.WriteLine($"Priority FPS goal: {(goal == 0 ? "off" : goal)}.");
                    }
                    int rate = staggerSides ? 60 : pacing.SideRate;
                    int pressureLimit = pressure.Sample();
                    if (priority != appliedPriority || rate != appliedSideRate || requested != appliedCenterGoal || pressureLimit != appliedPressure)
                    {
                        appliedPressure = pressureLimit;
                        long start = Stopwatch.GetTimestamp();
                        for (int i = 0; i < paneDue!.Length; i++)
                        {
                            int cap = CenterFramePacing.PaneFpsLimit(i, priority, availableFps![i], outputFps,
                                requested, pacing.SideRate, staggerSides);
                            if (i == 0 && priority != 0 && rate > 0 && !staggerSides)
                                Console.WriteLine($"Center capture budget while another pane has priority: {cap} FPS.");
                            if (i != 0 && i != priority && pressureLimit != 0) cap = Math.Min(cap, pressureLimit);
                            long period = CenterFramePacing.SelectionPeriod(cap, outputFps,
                                i == 0 || staggerSides ? TimeSpan.Zero : panes[i].CaptureInterval, Stopwatch.Frequency);
                            if (period == panePeriods![i]) continue;
                            panePeriods[i] = period;
                            paneDue[i] = start + period * i / paneDue.Length;
                        }
                        if (rate != appliedSideRate && (rate > 0 || appliedSideRate > 0))
                            Console.WriteLine($"Additional update limit on other panes: {(rate == 0 ? "off" : rate)}.");
                        appliedPriority = priority;
                        appliedSideRate = rate;
                        appliedCenterGoal = requested;
                    }
                }
                if (displayChanged())
                    throw new DisplayUnavailableException("Windows reported a display settings change.");
                if (nowElapsed >= nextDisplayCheck)
                {
                    trace.SampleCounters(presents, centerPresents, panes);
                    // The DXGI factory can go stale on an HDR change even when display bounds stay the same.
                    if (!factory.IsCurrent)
                        throw new DisplayUnavailableException("The DXGI display configuration changed.");
                    CheckDevice(device);
                    nextDisplayCheck = nowElapsed + TimeSpan.FromMilliseconds(250);
                }
                if (!started && nowElapsed.TotalSeconds >= 5)
                    throw new DisplayUnavailableException("A capture source did not supply its first frame.");
                if (started && seconds != 0 && nowElapsed.TotalSeconds >= seconds)
                    break;
                foreach (var pane in panes)
                    pane.CheckOpen();
                desktop?.CheckOpen();

                if (!pending)
                {
                    long sideDeadline = long.MaxValue;
                    if (panePeriods != null && !drawnHidden)
                    {
                        for (int i = 0; i < panes.Count; i++)
                            if (panePeriods[i] > 0 && panes[i].HasPendingFrame)
                                sideDeadline = Math.Min(sideDeadline, paneDue![i]);
                    }
                    int timeout = sideDeadline == long.MaxValue ? 100 : (int)Math.Clamp(
                        Math.Ceiling(Stopwatch.GetElapsedTime(Stopwatch.GetTimestamp(), sideDeadline).TotalMilliseconds), 0, 100);
                    long waitStart = waitTrace == null ? 0 : Stopwatch.GetTimestamp();
                    int wake = WaitHandle.WaitAny(captureSignals, timeout);
                    if (waitTrace is { Count: < 65536 })
                        waitTrace.Add((false, waitStart, Stopwatch.GetTimestamp(), wake, panes[0].HasPendingFrame));
                    if (wake == 0) break;
                    pending = wake == 1 || Stopwatch.GetTimestamp() >= sideDeadline;
                }
                bool showFps = tracked && fpsVisible();
                bool fpsChanged = showFps != drawnFps;
                bool hidden = pointer?.Hidden == true || zones?.Hidden == true;
                string? cameraHint = hidden ? cameraHideHint() : null;
                var handPointer = hidden ? null : zones?.Gestures.VisiblePointer;
                var gestureScales = zones?.GestureScales;
                var drag = hidden ? null : zones?.Preview;
                bool dragChanged = drag != drawnDrag;
                bool gestureChanged = handPointer != drawnHandPointer || gestureScales != drawnGestureScales;
                if (!pending && hidden == drawnHidden && cameraHint == drawnCameraHint && (drawnHidden || !fpsChanged) &&
                    !gestureChanged && !dragChanged &&
                    !(tracked && elapsed.Elapsed.TotalSeconds - counterTime >= 1))
                    continue;
                if (!slotAvailable)
                {
                    trace.Stage = "wait-for-slot";
                    heartbeat?.Write(20, 1);
                    long waitStart = slotWait == null && waitTrace == null ? 0 : Stopwatch.GetTimestamp();
                    int wake = WaitHandle.WaitAny(presentSignals, 100);
                    if (wake == WaitHandle.WaitTimeout)
                    {
                        trace.SlotTimeouts++;
                        heartbeat?.Write(12, trace.SlotTimeouts);
                    }
                    slotAvailable = wake == 1;
                    if (waitTrace is { Count: < 65536 })
                        waitTrace.Add((true, waitStart, Stopwatch.GetTimestamp(), wake, panes[0].HasPendingFrame));
                    slotWait?.Add(Stopwatch.GetElapsedTime(waitStart).TotalMilliseconds, elapsed.Elapsed.TotalSeconds);
                    if (!slotAvailable)
                        continue;
                }

                pending = false;
                trace.Stage = "capture";
                heartbeat?.Write(20, 2);
                long captureStart = captureWork == null ? 0 : Stopwatch.GetTimestamp();
                bool updated = desktopDrag?.Update(context, true, drag is { Desktop: true } ? drag.Window : 0) == true;
                if (!hidden || !started)
                {
                    long captureTick = panePeriods == null ? 0 : Stopwatch.GetTimestamp();
                    int serviced = 0;
                    for (int slot = 0; slot < panes.Count; slot++)
                    {
                        int i = panePeriods == null ? slot : CenterFramePacing.ServiceIndex(slot, priority, rotation, panes.Count);
                        var pane = panes[i];
                        if (started && panePeriods != null && i != priority && i != 0 && pane.HasPendingFrame &&
                            serviced >= 1 && Stopwatch.GetTimestamp() - captureTick > Stopwatch.Frequency / (2 * outputFps) &&
                            (panePeriods[i] == 0 || captureTick >= paneDue![i]))
                        {
                            pending = true;
                            continue;
                        }
                        if (panePeriods != null && panePeriods[i] > 0 && pane.Frames > 0)
                        {
                            if (captureTick < paneDue![i] || !pane.HasPendingFrame) continue;
                            long period = panePeriods[i];
                            paneDue[i] += period * ((captureTick - paneDue[i]) / period + 1);
                        }
                        trace.Source = i;
                        bool changed = pane.Update(context);
                        updated |= changed;
                        if (changed && i != priority && i != 0) serviced++;
                    }
                    if (panes.Count > 1) rotation = (rotation + 1) % (panes.Count - 1);
                    trace.Source = -1;
                    pending |= panes.Count != 0 && panes[0].HasRetainedFrame && (panePeriods == null || panePeriods[0] == 0);
                    for (int i = 0; i < windows.Count; i++)
                        updated |= windows[i].Update(context, true, zones!.MainZone == i ? 0 : zones.Source(i));
                    updated |= desktop?.Update(context) == true;
                    if (!started)
                        started = desktop != null ? desktop.Frames > 0 : panes.All(pane => pane.Frames != 0);
                    pending |= desktop?.HasRetainedFrame == true;
                }
                captureWork?.Add(Stopwatch.GetElapsedTime(captureStart).TotalMilliseconds, elapsed.Elapsed.TotalSeconds);
                var frame = readPose();
                var pose = frame?.Panes;
                var viewer = frame?.Viewer ?? default;
                if (tracked && trackerEnded())
                    throw new InvalidOperationException("The webcam tracking process ended.");
                if (tracked && pose == null)
                {
                    if (elapsed.Elapsed.TotalSeconds > 15)
                        throw new InvalidOperationException("The webcam supplied no initial pose.");
                    continue;
                }
                double sampleTime = elapsed.Elapsed.TotalSeconds;
                bool sampleDue = sampleTime - counterTime >= 1;
                bool refreshCounters = false;
                if (sampleDue)
                {
                    if (zones != null)
                    {
                        if (zoneProbe != null && !zoneProbe.Active) { zoneProbe.Dispose(); zoneProbe = null; }
                        if (zoneProbe == null && EventWaitHandle.TryOpenExisting($@"Local\VRMDesktopMotion-40", out var workload))
                        {
                            workload.Dispose();
                            zoneProbe = ZoneFrameProbe.Open(device, size, layouts.Count);
                        }
                    }
                    if (zones == null && EventWaitHandle.TryOpenExisting(motionEvent, out var activeProbe))
                    {
                        activeProbe.Dispose();
                        probe ??= new MotionProbe(device, markerTrace);
                    }
                    else if (probe != null)
                    {
                        probe.Dispose();
                        probe = null;
                    }
                    foreach (var counter in counters)
                        refreshCounters |= counter.Refresh(context, sampleTime - counterTime, showFps && !hidden);
                    counterTime = sampleTime;
                }
                trace.Stage = "background";
                bool backgroundChanged = background?.Update() == true;
                backgroundChanged |= liveBackground?.Update(context, sampleDue) == true;
                bool sceneActive = viewer.W > 0;
                backgroundChanged |= sceneActive ? tideVault?.Viewer != viewer : tideVault != null;
                if (hidden != drawnHidden)
                {
                    Console.WriteLine(hidden ? "Hiding monitors." : "Revealing monitors.");
                    startProgress = progress;
                    transitionStart = sampleTime;
                }
                double travel = (sampleTime - transitionStart) / transitionSeconds;
                progress = hidden ? Math.Min(1, startProgress + travel) : Math.Max(0, startProgress - travel);
                bool inMotion = progress > 0 && progress < 1;
                pending |= progress != (hidden ? 1 : 0);
                bool overlayChanged = dragChanged || gestureChanged || fpsChanged || (showFps && refreshCounters);
                if (zones?.NeedsBackdrop != true && progress == drawnProgress && hidden == drawnHidden && cameraHint == drawnCameraHint && !pending && !backgroundChanged && presents != 0 &&
                    (hidden || (!overlayChanged && !updated && pose == drawnPose)))
                {
                    if (sampleDue) ReportProgress(presents, true);
                    continue;
                }

                gpuTimes?.Begin(context, sampleTime);
                if (!sceneActive && tideVault != null)
                {
                    tideVault.Dispose();
                    tideVault = null;
                }
                if (sceneActive)
                {
                    tideVault ??= new TideVault(device, size);
                    tideVault.Render(context, viewer);
                    scaler!.Draw(context, target, tideVault.View, new Rectangle(Point.Empty, size));
                }
                else if (liveBackground?.View is { } wallpaper)
                    scaler!.Draw(context, target, wallpaper, new Rectangle(Point.Empty, size));
                else if (background?.Texture is { } picture)
                {
                    var covered = cropWallpaper && progress == 0 && gestureScales == null && pose != null && panes[0].Frames > 0
                        ? WallpaperCoverage.Interior(pose, size) : Rectangle.Empty;
                    if (covered.IsEmpty) context.CopyResource(backBuffer, picture);
                    else WallpaperCoverage.CopyOutside(context, backBuffer, picture, size, covered);
                }
                else
                    context.ClearRenderTargetView(target, new Color4(0f, 0f, 0f, 1f));
                gpuTimes?.BackgroundFinished(context);
                trace.Stage = "compose";
                heartbeat?.Write(20, 3);
                if (progress < 1 && pose != null && (pose != drawnPose || progress != drawnProgress ||
                    gestureScales != drawnGestureScales))
                {
                    if (pose != drawnPose || gestureScales != drawnGestureScales)
                        displayedPose = gestureScales == null ? pose : ProjectedWindows.ScalePose(pose, gestureScales);
                    if (inMotion)
                    {
                        TransformForHide(displayedPose!, animatedPose, (float)(progress * progress * (3 - 2 * progress)));
                        scaler!.UploadPose(context, animatedPose);
                    }
                    else scaler!.UploadPose(context, displayedPose!);
                    drawnPose = pose;
                    drawnGestureScales = gestureScales;
                }
                drawnProgress = progress;
                drawnHidden = hidden;
                drawnFps = showFps;
                drawnCameraHint = hidden && progress == 1 ? cameraHint : null;
                if (tracked && progress < 1)
                    scaler!.BeginTracked(context, target, size);
                var dragView = drag switch
                {
                    { Desktop: true } => desktopDrag?.View,
                    { Desktop: false } when zones!.Source(drag.Zone) == drag.Window => windows[drag.Zone].View,
                    _ => null,
                };
                for (int i = 0; progress < 1 && i < layouts.Count; i++)
                {
                    // Draw the center last where surfaces overlap.
                    int index = tracked ? (i + 1) % layouts.Count : i;
                    if (zones != null)
                    {
                        bool curved = PaneScaler.IsCurved(pose!,index);
                        var surface = zones.MainZone == index ? desktop!.ScaledView : windows[index].View;
                        bool lifted = drag is { Desktop: false } && drag.Zone == index && dragView != null;
                        if (!lifted && surface is { } app && (zones.MainZone != index || desktop!.Frames > 0))
                            scaler!.DrawTracked(context, (uint)index, app, showFps ? counters[index].View : null,
                                curved, sdrWhiteScale: zones.MainZone == index ? whiteScales[0] : 0);
                        else
                            scaler!.DrawGlass(context,(uint)index,curved,tideVault?.View ?? liveBackground?.View ?? background?.View(device));
                        continue;
                    }
                    var pane = panes[index];
                    if (pane.Frames == 0)
                        continue;
                    var area = pane.Layout.Destination;
                    if (tracked)
                        scaler!.DrawTracked(context, (uint)index, pane.ScaledView!, showFps ? counters[index].View : null,
                            PaneScaler.IsCurved(pose!, index), whiteScales[index]);
                    else if (pane.ScaledView is { } view)
                        scaler!.Draw(context, target, view, area);
                    else
                        context.CopySubresourceRegion(backBuffer, 0, (uint)area.X, (uint)area.Y, 0, pane.Image, 0);
                }
                if (tracked && progress < 1)
                    PaneScaler.EndTracked(context);
                drawnDrag = drag;
                if (drag != null && dragView != null && progress == 0)
                    scaler!.Draw(context, target, dragView, drag.Bounds);
                if (drawnCameraHint is not null && cameraNotice is not null)
                    scaler!.Draw(context, target, cameraNotice.GetView(device, drawnCameraHint), cameraNotice.Bounds(size), overlay: true);
                drawnHandPointer = progress == 0 ? handPointer : null;
                if (drawnHandPointer != null)
                    handSprite!.Draw(device, context, scaler!, target, drawnHandPointer, size);
                gpuTimes?.End(context);
                if (zones?.NeedsBackdrop == true)
                    zones.SampleBackdrop(device, context, backBuffer, scaler!);
                zoneProbe?.Sample(context, backBuffer);
                trace.Stage = "present";
                heartbeat?.Write(20, 4);
                long submit = trace.LastSubmit = Stopwatch.GetTimestamp();
                var result = swapChain.Present(1, PresentFlags.None);
                trace.Presented(Stopwatch.GetTimestamp());
                result.CheckError();
                trace.Stage = "post-present";
                heartbeat?.Write(20, 5);
                if (sampleDue || !workspaceReadySignaled) ReportProgress(presents, false);
                slotAvailable = false;
                if (result.Code == 0)
                {
                    if (presentationTrace is { Count: < 32768 })
                    {
                        var status = swapChain.GetFrameStatistics(out var stats);
                        presentationTrace.Add((submit, swapChain.LastPresentCount, stats, Stopwatch.GetTimestamp(), status.Code));
                    }
                    if (progress == 0 && pose != null)
                    {
                        pointer?.PresentPose(pose);
                        zones?.Present(pose, displayedPose!);
                    }
                    if (started && !workspaceReadySignaled)
                    {
                        workspaceReady?.Set();
                        firstPresent();
                        workspaceReadySignaled = true;
                    }
                    RecordPresent(submit, sampleTime);
                    if (centerSubmitTrace is { Count: < 32768 } && panes[0].Frames != lastTracedCenterFrame)
                    {
                        lastTracedCenterFrame = panes[0].Frames;
                        centerSubmitTrace.Add((submit, lastTracedCenterFrame));
                    }
                    if (priority != 0 && pacing?.Goal > 0 && !hidden && panes[priority].CaptureTimestamp is TimeSpan timestamp &&
                        timestamp != priorityTimestamp)
                    {
                        priorityTimestamp = timestamp;
                        priorityPresents++;
                    }
                    if (!hidden) probe?.Presented(context, panes[0].Image, submit, panes[0].CaptureTimestamp);
                    for (int i = 0; !hidden && i < counters.Count; i++)
                        counters[i].Presented(zones == null ? panes[i].CaptureTimestamp :
                            zones.MainZone == i ? desktop!.CaptureTimestamp : windows[i].Timestamp);
                }
                double now = elapsed.Elapsed.TotalSeconds;
                if (zones == null && (tracked || probe != null) && now - reportTime >= 1)
                {
                    int arrivals = panes[0].Arrivals;
                    var timestamp = panes[0].CaptureTimestamp;
                    staleIntervals = !hidden && timestamp.HasValue && previousCapture == timestamp && arrivals > reportArrivals
                        ? staleIntervals + 1 : 0;
                    if (staleIntervals == 3)
                        Console.WriteLine("Center capture timestamp unchanged across three reporting intervals despite callbacks.");
                    previousCapture = timestamp;
                    if (pacing != null)
                    {
                        double interval = now - reportTime;
                        double busiestOther = 0;
                        for (int i = 0; i < panes.Count; i++)
                        {
                            int frames = counters[i].TotalPresented;
                            double fps = (frames - previousPaneFrames![i]) / interval;
                            previousPaneFrames[i] = frames;
                            if (i > 0) sideRates![i - 1] = fps;
                            busiestOther = Math.Max(busiestOther, CenterFramePacing.ThrottleableRate(
                                i, priority, fps, availableFps![i], appliedCenterGoal));
                        }
                        Console.WriteLine($"Distinct side frames/s (source order): {string.Join(", ", sideRates!.Select(rate => rate.ToString("F1", System.Globalization.CultureInfo.InvariantCulture)))}.");
                        int priorityArrivals = panes[priority].Arrivals;
                        int priorityFrames = priority == 0 ? centerPresents - reportCenter : priorityPresents - reportPriorityPresents;
                        if (!priorityChanged)
                            pacing.Sample(priorityFrames / interval,
                                (priorityArrivals - reportPriorityArrivals) / interval, busiestOther);
                        priorityChanged = false;
                        reportPriorityPresents = priorityPresents;
                        reportPriorityArrivals = priorityArrivals;
                    }
                    Console.WriteLine($"Tracked desktop: {(centerPresents-reportCenter)/(now-reportTime):F1} distinct center frames/s, {(presents-reportPresents)/(now-reportTime):F1} presents/s, {(arrivals-reportArrivals)/(now-reportTime):F1} center capture callbacks/s.");
                    if (profileCenter)
                    {
                        var current = CenterSelectionSnapshot.Read(panes[0]);
                        var deltaSelected = current.Selected - previousSelection.Selected;
                        var deltaSuperseded = current.Superseded - previousSelection.Superseded;
                        // Fresh pool frames are either copied, superseded or still retained at the boundary.
                        var dequeued = deltaSelected + deltaSuperseded + current.Pending - previousSelection.Pending;
                        Console.WriteLine($"Center selection: qpc_start={previousSelection.Qpc} qpc_end={current.Qpc} " +
                            $"qpc_hz={Stopwatch.Frequency} utc_end_ms={DateTimeOffset.UtcNow.ToUnixTimeMilliseconds()} " +
                            $"callbacks={current.Callbacks-previousSelection.Callbacks} dequeued={dequeued} " +
                            $"superseded={deltaSuperseded} selected={deltaSelected} retained={current.Retained-previousSelection.Retained} " +
                            $"pending_start={previousSelection.Pending} pending_end={current.Pending} " +
                            $"distinct_submitted={centerPresents-reportCenter} presents={presents-reportPresents} " +
                            $"marker_ids={probe?.UniqueIds ?? -1} marker_skipped={probe?.SkippedIds ?? -1} " +
                            $"marker_busy={probe?.BusyReadbacks ?? -1} marker_invalid={probe?.InvalidSamples ?? -1} " +
                            $"first_marker={probe?.FirstChangedId ?? -1} last_marker={probe?.LastChangedId ?? -1}");
                        previousSelection = current;
                    }
                    probe?.Report(now - reportTime);
                    reportArrivals = arrivals;
                    reportTime = now;
                    reportCenter = centerPresents;
                    reportPresents = presents;
                }
            }
        }
        finally
        {
            if (elapsed.IsRunning)
            {
                long workerBytes = GC.GetAllocatedBytesForCurrentThread() - workerAllocationStart;
                Console.WriteLine($"Managed render-thread allocations: {workerBytes:N0} bytes. Gen 0 collections during rendering: {GC.CollectionCount(0) - collectionsStart}.");
            }
            Console.WriteLine($"Presented {presents} frames in {elapsed.Elapsed.TotalSeconds:F2}s. Distinct center capture timestamps submitted: {centerPresents}.");
            if (panes.Count != 0) panes[0].ReportSelectionTrace();
            if (waitTrace != null)
                foreach (var row in waitTrace)
                    Console.WriteLine($"Render wait: {(row.Slot ? "slot" : "capture")},{row.Start},{row.End},{row.Wake},{(row.Pending ? 1 : 0)}");
            if (centerSubmitTrace != null)
                foreach (var row in centerSubmitTrace)
                    Console.WriteLine($"Center submit: {row.Qpc},{row.Sequence}");
            if (markerTrace != null)
                foreach (var row in markerTrace)
                    Console.WriteLine($"Center marker submit: {row.Id},{row.Submit}");
            if (presentationTrace != null)
                foreach (var row in presentationTrace)
                    Console.WriteLine($"DXGI present: {row.Submit},{row.Last},{row.Stats.PresentCount},{row.Stats.PresentRefreshCount},{row.Stats.SyncRefreshCount},{row.Stats.SyncQPCTime},{row.Sample},{row.Status}");
            foreach (var pane in panes)
            {
                Console.WriteLine($"{pane.Layout.Screen.DeviceName}: {pane.Frames} captured, {pane.Superseded} superseded before composition, {pane.RetainedForNextPresent} retained for the following refresh.");
                pane.Dispose();
            }
            probe?.Dispose();
            tideVault?.Dispose();
            zoneProbe?.Dispose();
            foreach (var captured in windows) captured.Dispose();
            foreach (var counter in counters) counter.Dispose();
            Report("Center dequeue to Present call", centerSubmitDelay);
            Report("Present interval", presentIntervals);
            Report("Present call duration", submitTimes);
            if (slotWait != null && captureWork != null)
            {
                Report("DXGI presentation-slot wait", slotWait);
                Report("Capture dequeue and copy submission", captureWork);
            }
        }
    }

    public void Signal()
    {
        // An in-flight WinRT callback can finish after the pool unsubscribes.
        try { changed.Set(); }
        catch (ObjectDisposedException) { }
    }

    public static bool CanRecover(Exception error, bool canRetryInvalidState) =>
        error is DisplayUnavailableException || error.HResult switch
        {
            unchecked((int)0x887A0005) => true, // DXGI_ERROR_DEVICE_REMOVED
            unchecked((int)0x887A0007) => true, // DXGI_ERROR_DEVICE_RESET
            unchecked((int)0x887A0022) => true, // DXGI_ERROR_NOT_CURRENTLY_AVAILABLE
            unchecked((int)0x887A0026) => true, // DXGI_ERROR_ACCESS_LOST
            unchecked((int)0x80000013) => true, // RO_E_CLOSED
            unchecked((int)0x80070005) => canRetryInvalidState,
            unchecked((int)0x80070057) => canRetryInvalidState, // E_INVALIDARG during reconfiguration
            unchecked((int)0x887A0001) => canRetryInvalidState, // DXGI_ERROR_INVALID_CALL during reconfiguration
            _ => false
        };

    internal static void CheckDevice(ID3D11Device device, Exception? operation = null)
    {
        var reason = device.DeviceRemovedReason;
        if (reason.Failure)
            throw new DisplayUnavailableException(reason.Code, operation);
    }

    private static void TransformForHide(float[] pose, float[] result, float amount)
    {
        for (int i = 0; i < pose.Length; i += 5)
        {
            float w = pose[i+3];
            result[i] = pose[i] * (1 - amount);
            result[i+1] = pose[i+1] + amount * (-w - pose[i+1]);
            result[i+2] = pose[i+2];
            result[i+3] = w;
            result[i+4] = pose[i+4];
        }
    }

    private readonly record struct CenterSelectionSnapshot(long Qpc, int Callbacks, int Selected, int Superseded,
        int Retained, int Pending)
    {
        internal static CenterSelectionSnapshot Read(PaneCapture pane) => new(Stopwatch.GetTimestamp(),
            pane.Arrivals, pane.Frames, pane.Superseded, pane.RetainedForNextPresent, pane.HasRetainedFrame ? 1 : 0);
    }

    private void RecordPresent(long submit, double elapsedSeconds)
    {
        presents++;
        submitTimes.Add(Stopwatch.GetElapsedTime(submit, trace.LastReturn).TotalMilliseconds, elapsedSeconds);
        if (lastPresent != 0)
            presentIntervals.Add(Stopwatch.GetElapsedTime(lastPresent, submit).TotalMilliseconds, elapsedSeconds);
        lastPresent = submit;
        if (panes.Count == 0) return;
        var center = panes[0];
        if (center.Frames == lastCenterFrame)
            return;
        lastCenterFrame = center.Frames;
        if (center.CaptureTimestamp is TimeSpan timestamp)
        {
            if (timestamp == lastCenterTimestamp)
                return;
            lastCenterTimestamp = timestamp;
        }
        centerPresents++;
        centerSubmitDelay.Add(Stopwatch.GetElapsedTime(center.LastDequeuedAt, submit).TotalMilliseconds, elapsedSeconds);
    }

    private static void Report(string label, TimingHistogram samples)
    {
        if (samples.Count > 0)
            Console.WriteLine($"{label}: p50 {samples.Percentile(.5):F2} ms, p95 {samples.Percentile(.95):F2} ms, p99 {samples.Percentile(.99):F2} ms, max {samples.Maximum:F2} ms at {samples.WorstTime:F2} s ({samples.Count} samples).");
    }

    private static IDXGIAdapter1 FindOutputAdapter(IDXGIFactory2 factory, string display)
    {
        for (uint i = 0; factory.EnumAdapters1(i, out var adapter).Success; i++)
        {
            for (uint j = 0; adapter.EnumOutputs(j, out var candidate).Success; j++)
            {
                using (candidate)
                    if (candidate.Description.DeviceName == display)
                        return adapter;
            }
            adapter.Dispose();
        }
        throw new DisplayUnavailableException($"No graphics adapter owns {display}.");
    }

    public void Dispose() => changed.Dispose();

    private sealed class DxgiWaitHandle : WaitHandle
    {
        public DxgiWaitHandle(nint handle)
        {
            if (handle == 0)
                throw new InvalidOperationException("DXGI did not provide a frame-latency wait handle.");
            SafeWaitHandle = new SafeWaitHandle(handle, ownsHandle: true);
        }
    }
}
