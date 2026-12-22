using System.Diagnostics;
using System.IO.MemoryMappedFiles;
using Vortice.Direct3D;
using Vortice.Direct3D11;
using Vortice.DXGI;
using Vortice.Mathematics;

try
{
    return Run(args);
}
catch (SharpGen.Runtime.SharpGenException error) when ((uint)error.HResult is 0x887A0026 or 0x887A0005 or 0x887A0007)
{
    Console.Error.WriteLine($"Desktop motion measurement interrupted by a display change (0x{error.HResult:X8}).");
    return 1;
}

static int Run(string[] args)
{
    Application.SetHighDpiMode(HighDpiMode.PerMonitorV2);
    bool paneMarker = args.Skip(2).Contains("--pane-marker");
    bool fullscreen = args.Skip(2).Contains("--borderless");
    bool zone = args.Length == 10 && args[2] == "--zone";
    bool producer = zone || args.Length >= 2 && args.Skip(2).All(arg => arg is "--pane-marker" or "--borderless");
    bool observe = (args.Length is 3 or 4 || (args.Length >= 6 && args.Length % 3 == 0)) && args[2] == "--observe-output";
    bool content = args.Length == 5 && args[2] == "--observe-content";
    if ((!producer && !observe && !content) || !int.TryParse(args[0], out int id) ||
        !int.TryParse(args[1], out int seconds) || seconds < 1)
    {
        Console.Error.WriteLine("Usage: DesktopMotion <display> <seconds> [[--pane-marker] [--borderless] | --zone tag x y width height bufferWidth bufferHeight | --observe-content x y | --observe-output [source tag [x y [side-tag x y]...]]]");
        return 2;
    }
    var screen = Screen.AllScreens.FirstOrDefault(s => s.DeviceName == $@"\\.\DISPLAY{id}");
    if (screen == null)
    {
        Console.Error.WriteLine($"Display {id} is no longer active.");
        return 1;
    }
    if (observe || content)
    {
        using var observerFactory = DXGI.CreateDXGIFactory1<IDXGIFactory2>();
        using var observerAdapter = FindAdapter(observerFactory, screen.DeviceName);
        if (content) return OutputObserver.MeasureContent(observerAdapter, screen, seconds, new Point(int.Parse(args[3]), int.Parse(args[4])));
        using var times = args.Length >= 4 ? MemoryMappedFile.OpenExisting(
            $@"Local\VRMFrameTimes-{int.Parse(args[3])}", MemoryMappedFileRights.Read) : null;
        using var reader = times?.CreateViewAccessor(0, 0, MemoryMappedFileAccess.Read);
        var point = args.Length >= 6 ? new Point(int.Parse(args[4]), int.Parse(args[5])) : (Point?)null;
        int markerRed = point.HasValue ? MarkerRed(int.Parse(args[3])) : 169;
        var markers = new List<OutputObserver.Marker> {
            new("Output", point ?? new Point(screen.Bounds.Width / 2 - 12, screen.Bounds.Height / 2 - 12), markerRed)
        };
        for (int i = 6; i < args.Length; i += 3)
            markers.Add(new($"Side {i / 3 - 1}", new(int.Parse(args[i+1]), int.Parse(args[i+2])), MarkerRed(int.Parse(args[i]))));
        return OutputObserver.Measure(observerAdapter, screen, seconds, reader, markers);
    }
    int tag = zone ? int.Parse(args[3]) : id;
    var zoneBounds = zone ? new Rectangle(screen.Bounds.X + int.Parse(args[4]), screen.Bounds.Y + int.Parse(args[5]),
        int.Parse(args[6]), int.Parse(args[7])) : Rectangle.Empty;
    if (zone && (!screen.Bounds.Contains(zoneBounds) || zoneBounds.Width < 1 || zoneBounds.Height < 1))
        throw new ArgumentException("Zone is outside the selected output.");
    var producerBounds = zone ? zoneBounds : fullscreen ? screen.Bounds : new Rectangle(screen.Bounds.X + 100, screen.Bounds.Y + 100,
        Math.Min(Math.Max(1000, screen.Bounds.Width / 2), screen.Bounds.Width - 100),
        Math.Min(Math.Max(600, screen.Bounds.Height / 2), screen.Bounds.Height - 100));
    using var window = new Form
    {
        Text = "VRM desktop motion benchmark",
        FormBorderStyle = FormBorderStyle.None,
        // A transient, owned window stays out of workspace placement history.
        ShowInTaskbar = zone,
        TopMost = !zone,
        StartPosition = FormStartPosition.Manual,
        Bounds = producerBounds
    };
    window.Show();
    // First-show placement can move a new HWND to the primary display. Anchor the
    // actual client before sizing the swap chain and computing marker coordinates.
    if (window.Bounds != producerBounds)
        window.Bounds = producerBounds;
    window.Activate();
    // The six-display witness is positioned relative to producerBounds. Shell
    // placement may move earlier producers when subsequent windows activate.
    if (paneMarker && Environment.GetEnvironmentVariable("VRM_BENCH_SIX_STANDARD") == "1")
    {
        bool anchoring = false;
        void Anchor(object? sender, EventArgs e)
        {
            if (anchoring || window.IsDisposed || window.Bounds == producerBounds) return;
            anchoring = true;
            try
            {
                Console.WriteLine($"Restoring benchmark bounds: {window.Bounds} -> {producerBounds}.");
                window.Bounds = producerBounds;
            }
            finally { anchoring = false; }
        }
        window.LocationChanged += Anchor;
        window.SizeChanged += Anchor;
        Anchor(null, EventArgs.Empty);
    }
    using var factory = DXGI.CreateDXGIFactory1<IDXGIFactory2>();
    using var adapter = FindAdapter(factory, screen.DeviceName, Environment.GetEnvironmentVariable("VRM_BENCH_RENDER_ADAPTER"));
    D3D11.D3D11CreateDevice(adapter, DriverType.Unknown, DeviceCreationFlags.BgraSupport,
        [FeatureLevel.Level_11_0], out ID3D11Device device, out ID3D11DeviceContext context).CheckError();
    using var ownedDevice = device;
    using var ownedContext = context;
    var description = new SwapChainDescription1
    {
        Width = zone ? uint.Parse(args[8]) : (uint)window.ClientSize.Width,
        Height = zone ? uint.Parse(args[9]) : (uint)window.ClientSize.Height,
        Format = Format.B8G8R8A8_UNorm, SampleDescription = new(1, 0),
        BufferUsage = Usage.RenderTargetOutput, BufferCount = 2, SwapEffect = SwapEffect.FlipDiscard
    };
    using var swap = factory.CreateSwapChainForHwnd(device, window.Handle, description);
    using var back = swap.GetBuffer<ID3D11Texture2D>(0);
    using var target = device.CreateRenderTargetView(back);
    using var bar = device.CreateTexture2D(new Texture2DDescription
    {
        Width = 16, Height = description.Height / 2, ArraySize = 1, MipLevels = 1,
        Format = description.Format, SampleDescription = new(1, 0), BindFlags = BindFlags.RenderTarget
    });
    using var barTarget = device.CreateRenderTargetView(bar);
    context.ClearRenderTargetView(barTarget, new Color4(.5f, .8f, .7f, 1));
    Console.WriteLine($"{screen.DeviceName} on {adapter.Description1.Description} (LUID {adapter.Description1.Luid}). Source presents use sync interval 1.");
    var clock = Stopwatch.StartNew();
    double previous = 0;
    int intervalFrames = 0;
    var presentTrace = Environment.GetEnvironmentVariable("VRM_PROFILE_CENTER_PRODUCER") == "1" ? new List<long>(256) : null;
    long lastPresentStart = 0, lastPresentEnd = 0;
    long longestPresentStart = 0, longestPresentEnd = 0;
    double maxSubmitGap = 0, maxPresentWait = 0, maxPreparation = 0;
    using var stamp = device.CreateTexture2D(new Texture2DDescription
    {
        Width = 2, Height = 1, ArraySize = 1, MipLevels = 1,
        Format = description.Format, SampleDescription = new(1, 0)
    });
    using var probeEvent = new EventWaitHandle(true, EventResetMode.ManualReset, $@"Local\VRMDesktopMotion-{tag}");
    using var timesMap = MemoryMappedFile.CreateNew($@"Local\VRMFrameTimes-{tag}", 65536 * sizeof(long));
    using var frameTimes = timesMap.CreateViewAccessor();
    // The six-display verifier restores these borderless windows to their requested
    // bounds if shell placement moves them during startup.
    var clientOrigin = paneMarker && Environment.GetEnvironmentVariable("VRM_BENCH_SIX_STANDARD") == "1"
        ? producerBounds.Location : window.PointToScreen(Point.Empty);
    int offsetX = clientOrigin.X - screen.Bounds.X, offsetY = clientOrigin.Y - screen.Bounds.Y;
    int pivotX = screen.Bounds.Width / 2 - offsetX, pivotY = screen.Bounds.Height / 2 - offsetY;
    if (zone) { pivotX = (int)description.Width / 2; pivotY = (int)description.Height / 2; }
    // The observer samples a fixed output pixel while the tracked side panes rotate.
    // Leave room around the pivot and keep the witness entirely inside the client.
    int halfWidth = Math.Min(paneMarker ? 192 : 32, Math.Min(pivotX, (int)description.Width - pivotX));
    int halfHeight = Math.Min(paneMarker ? 128 : 32, Math.Min(pivotY, (int)description.Height - pivotY));
    bool fits = halfWidth > 0 && halfHeight > 0;
    using var witness = device.CreateTexture2D(new Texture2DDescription
    {
        Width = (uint)Math.Max(1, 2 * halfWidth), Height = (uint)Math.Max(1, 2 * halfHeight),
        ArraySize = 1, MipLevels = 1, Format = description.Format,
        SampleDescription = new(1, 0), BindFlags = BindFlags.RenderTarget
    });
    using var witnessTarget = device.CreateRenderTargetView(witness);
    int witnessX = pivotX - halfWidth, witnessY = pivotY - halfHeight;
    int witnessRed = zone || paneMarker ? MarkerRed(tag) : 169;
    uint frameId = 0;
    uint x = 0;
    int sourceFpsLimit = !fullscreen && int.TryParse(Environment.GetEnvironmentVariable("VRM_BENCH_SOURCE_FPS_LIMIT"), out int limit)
        && limit > 0 ? limit : 0;
    double nextFrame = clock.Elapsed.TotalSeconds;
    if (sourceFpsLimit > 0)
        Console.WriteLine($"Producer cap: {sourceFpsLimit} FPS.");
    while (clock.Elapsed.TotalSeconds < seconds && !window.IsDisposed)
    {
        Application.DoEvents();
        if (window.IsDisposed) break;
        if (sourceFpsLimit > 0)
        {
            double nowForPacing = clock.Elapsed.TotalSeconds;
            if (nowForPacing < nextFrame)
            {
                Thread.Sleep(1);
                continue;
            }
            nextFrame = Math.Max(nextFrame + 1.0 / sourceFpsLimit, nowForPacing);
        }
        context.ClearRenderTargetView(target, new Color4(.15f, .22f, .25f, 1));
        x = (x + 5) % (description.Width - 16);
        context.CopySubresourceRegion(back, 0, x, description.Height / 4, 0, bar, 0);
        // VRM samples the source at (116,116) for this opt-in frame identity check.
        ulong signature = 0xff304d5300000000UL | 0xffa90000U | (frameId++ & 0xffff);
        unsafe { context.UpdateSubresource(stamp, 0, null, (nint)(&signature), 8, 0); }
        if (!zone)
            context.CopySubresourceRegion(back, 0, (uint)(116-offsetX), (uint)(116-offsetY), 0, stamp, 0);
        if (fits)
        {
            // The pinned center pivot projects this block onto the middle of the physical output.
            uint code = (uint)(signature & 0xffff);
            context.ClearRenderTargetView(witnessTarget, new Color4(witnessRed / 255f, (code >> 8) / 255f, (code & 255) / 255f, 1));
            context.CopySubresourceRegion(back, 0, (uint)witnessX, (uint)witnessY, 0, witness, 0);
        }
        long submit = Stopwatch.GetTimestamp();
        frameTimes.Write((long)(signature & 0xffff) * sizeof(long), submit);
        var result = swap.Present(1, PresentFlags.None);
        long completed = Stopwatch.GetTimestamp();
        if (result.Failure)
        {
            Console.Error.WriteLine($"DesktopMotion Present failed on {screen.DeviceName} at QPC {completed}. " +
                $"HRESULT 0x{result.Code:X8}, device removal reason 0x{device.DeviceRemovedReason.Code:X8}.");
            return 1;
        }
        if (lastPresentStart != 0)
        {
            maxSubmitGap = Math.Max(maxSubmitGap, Stopwatch.GetElapsedTime(lastPresentStart, submit).TotalMilliseconds);
            maxPreparation = Math.Max(maxPreparation, Stopwatch.GetElapsedTime(lastPresentEnd, submit).TotalMilliseconds);
        }
        double presentWait = Stopwatch.GetElapsedTime(submit, completed).TotalMilliseconds;
        if (presentWait > maxPresentWait)
        {
            maxPresentWait = presentWait;
            longestPresentStart = submit;
            longestPresentEnd = completed;
        }
        lastPresentStart = submit;
        lastPresentEnd = completed;
        if (result.Code == 0)
        {
            intervalFrames++;
            presentTrace?.Add(submit);
        }
        double now = clock.Elapsed.TotalSeconds;
        if (now - previous >= 1)
        {
            Console.WriteLine($"{DateTime.UtcNow:HH:mm:ss.fff}  {intervalFrames / (now - previous):F1} source presents/s; longest submit interval {maxSubmitGap:F2} ms, Present {maxPresentWait:F2} ms, between presents {maxPreparation:F2} ms, window {now - previous:F4} s ending {DateTimeOffset.UtcNow.ToUnixTimeMilliseconds()}.");
            if (fullscreen && maxPresentWait >= 30)
                Console.WriteLine($"Center producer stall QPC: {longestPresentStart},{longestPresentEnd}.");
            if (presentTrace != null)
            {
                Console.WriteLine($"Center source QPC: {string.Join(',', presentTrace)}");
                presentTrace.Clear();
            }
            maxSubmitGap = maxPresentWait = maxPreparation = 0;
            previous = now;
            intervalFrames = 0;
        }
    }
    return 0;
}

static int MarkerRed(int display) => 128 + display % 96;

static IDXGIAdapter1 FindAdapter(IDXGIFactory2 factory, string display, string name = null)
{
    for (uint i = 0; factory.EnumAdapters1(i, out var adapter).Success; i++)
    {
        if (!string.IsNullOrWhiteSpace(name))
        {
            if (adapter.Description1.Description.Contains(name, StringComparison.OrdinalIgnoreCase)) return adapter;
            adapter.Dispose();
            continue;
        }
        for (uint j = 0; adapter.EnumOutputs(j, out var output).Success; j++)
            using (output)
                if (output.Description.DeviceName == display) return adapter;
        adapter.Dispose();
    }
    throw new InvalidOperationException($"No matching adapter found for {name ?? display}.");
}

