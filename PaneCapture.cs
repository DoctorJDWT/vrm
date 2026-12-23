using System.Diagnostics;
using Vortice.Direct3D11;
using Vortice.DXGI;
using Vortice.Mathematics;
using Windows.Graphics.Capture;
using Windows.Graphics.DirectX;
using Windows.Graphics.DirectX.Direct3D11;

namespace Vrm;

internal sealed class PaneCapture : IDisposable
{
    private readonly GraphicsCaptureItem item;
    private readonly Direct3D11CaptureFramePool pool;
    private readonly GraphicsCaptureSession session;
    private readonly Action signal;
    private readonly Box sourceBox;
    private readonly System.Drawing.Size captureSize;
    private readonly TimeSpan retentionBudget;
    private readonly TimeSpan retentionLeadTolerance;
    private readonly List<SelectionSample>? selectionTrace;
    private readonly long[]? arrivalTrace;
    private Direct3D11CaptureFrame? retained;
    public int RetainedForNextPresent { get; private set; }
    public bool HasRetainedFrame => retained != null;
    public bool HasPendingFrame => HasRetainedFrame || Volatile.Read(ref framePending) != 0;
    private bool closed;
    private int arrivals;
    private int framePending = 1;
    public int Arrivals => Volatile.Read(ref arrivals);
    public TimeSpan CaptureInterval { get; }
    public PaneLayout Layout { get; }
    public ID3D11Texture2D Image { get; }
    public ID3D11ShaderResourceView? ScaledView { get; }
    public int Frames { get; private set; }
    public int Superseded { get; private set; }
    public TimeSpan? CaptureTimestamp { get; private set; }
    public long LastDequeuedAt { get; private set; }

    public PaneCapture(PaneLayout layout, IDirect3DDevice captureDevice, ID3D11Device device, Action signal, TimeSpan? outputInterval, bool captureCursor, bool tracked = false, bool smoothCenter = false, TimeSpan? sideInterval = null, bool captureScRgb = false, bool profileSelection = false, bool allowCaptureLead = false, bool singleBuffer = false)
    {
        Layout = layout;
        selectionTrace = profileSelection ? new(32768) : null;
        arrivalTrace = profileSelection ? new long[32768] : null;
        if (smoothCenter && outputInterval.HasValue)
        {
            retentionBudget = outputInterval.Value + TimeSpan.FromMilliseconds(1);
            // WGC timestamps can lead the selection clock by part of a refresh.
            if (allowCaptureLead || Environment.GetEnvironmentVariable("VRM_BENCH_CAPTURE_LEAD") == "1")
                retentionLeadTolerance = outputInterval.Value;
        }
        this.signal = signal;
        var bounds = layout.Screen.Bounds;
        captureSize = bounds.Size;
        var area = layout.Source;
        sourceBox = new Box(area.Left - bounds.Left, area.Top - bounds.Top, 0, area.Right - bounds.Left, area.Bottom - bounds.Top, 1);
        item = CaptureInterop.ForMonitor(bounds);
        var itemSize = item.Size;
        if (itemSize.Width != captureSize.Width || itemSize.Height != captureSize.Height)
            throw new DisplayUnavailableException($"Capture size for {layout.Screen.DeviceName} differs from its desktop bounds.");
        var description = new Texture2DDescription
        {
            Width = (uint)layout.Source.Width,
            Height = (uint)layout.Source.Height,
            MipLevels = 1,
            ArraySize = 1,
            Format = captureScRgb ? Format.R16G16B16A16_Float : Format.B8G8R8A8_UNorm,
            SampleDescription = new(1, 0),
            Usage = ResourceUsage.Default,
            BindFlags = (layout.Scales || tracked) ? BindFlags.ShaderResource : BindFlags.None
        };
        Image = device.CreateTexture2D(description);
        try
        {
            if (layout.Scales || tracked)
                ScaledView = device.CreateShaderResourceView(Image);
            var captureFormat = captureScRgb ? DirectXPixelFormat.R16G16B16A16Float : DirectXPixelFormat.B8G8R8A8UIntNormalized;
            pool = Direct3D11CaptureFramePool.CreateFreeThreaded(captureDevice, captureFormat, retentionBudget != TimeSpan.Zero ? 3 : singleBuffer ? 1 : 2, itemSize);
            try
            {
                session = pool.CreateCaptureSession(item);
                try
                {
                    if (!captureCursor)
                        session.IsCursorCaptureEnabled = false;
                    if (outputInterval is TimeSpan interval && OperatingSystem.IsWindowsVersionAtLeast(10, 0, 26100))
                    {
                        TimeSpan configured = session.MinUpdateInterval;
                        if (sideInterval.HasValue)
                            session.MinUpdateInterval = sideInterval.Value;
                        else if (interval < configured)
                            session.MinUpdateInterval = TimeSpan.Zero;
                        CaptureInterval = session.MinUpdateInterval;
                        Console.WriteLine($"{layout.Screen.DeviceName} capture minimum interval: {CaptureInterval.TotalMilliseconds:F2} ms on a {interval.TotalMilliseconds:F2} ms output.");
                    }
                    item.Closed += ItemClosed;
                    pool.FrameArrived += FrameArrived;
                }
                catch
                {
                    item.Closed -= ItemClosed;
                    session.Dispose();
                    throw;
                }
            }
            catch { pool.Dispose(); throw; }
        }
        catch { ScaledView?.Dispose(); Image.Dispose(); throw; }
    }

    private void ItemClosed(GraphicsCaptureItem sender, object args)
    {
        Volatile.Write(ref closed, true);
        signal();
    }

    private void FrameArrived(Direct3D11CaptureFramePool sender, object args)
    {
        var sequence = Interlocked.Increment(ref arrivals);
        if (arrivalTrace != null && (uint)(sequence - 1) < (uint)arrivalTrace.Length)
            Volatile.Write(ref arrivalTrace[sequence - 1], Stopwatch.GetTimestamp());
        if (Interlocked.Exchange(ref framePending, 1) == 0)
            signal();
    }

    public void Start() => session.StartCapture();

    public void CheckOpen()
    {
        if (Volatile.Read(ref closed))
            throw new DisplayUnavailableException($"Capture ended on {Layout.Screen.DeviceName}.");
    }

    public bool Update(ID3D11DeviceContext context)
    {
        if (!HasPendingFrame)
            return false;
        // Re-arm before polling so an arrival during the drain schedules another inspection.
        Interlocked.Exchange(ref framePending, 0);
        bool reused = retained != null;
        using var first = retained ?? pool.TryGetNextFrame();
        retained = null;
        if (first is null)
            return false;
        Direct3D11CaptureFrame? candidate = null;
        Direct3D11CaptureFrame? third = null;
        try
        {
            candidate = pool.TryGetNextFrame();
            if (candidate != null && retentionBudget != TimeSpan.Zero)
                third = pool.TryGetNextFrame();
            // Always consider the newest frame in the pool. Keep the last pair only
            // when the older one is still recent enough for this refresh.
            var displaced = third == null ? null : candidate;
            if (third != null) Superseded++;
            var older = displaced ?? first;
            var newest = third ?? candidate;
            long selectionQpc = 0;
            long olderAgeTicks = 0;
            string decision = newest == null ? "single" : "unpaced";
            if (newest != null && retentionBudget != TimeSpan.Zero)
            {
                selectionQpc = Stopwatch.GetTimestamp();
                var age = Stopwatch.GetElapsedTime(0, selectionQpc) - older.SystemRelativeTime;
                olderAgeTicks = age.Ticks;
                if (age >= -retentionLeadTolerance && age <= retentionBudget)
                {
                    retained = newest;
                    RetainedForNextPresent++;
                    newest = null;
                    decision = "retained";
                }
                else
                    decision = age < -retentionLeadTolerance ? "ahead" : "stale";
            }
            var newer = newest;
            if (newer != null) Superseded++;
            var frame = newer ?? older;
            LastDequeuedAt = Stopwatch.GetTimestamp();
            var contentSize = frame.ContentSize;
            if (contentSize.Width != captureSize.Width || contentSize.Height != captureSize.Height)
                throw new DisplayUnavailableException($"Capture mode changed on {Layout.Screen.DeviceName}.");

            using var texture = CaptureInterop.GetTexture(frame);
            context.CopySubresourceRegion(Image, 0, 0, 0, 0, texture, 0, sourceBox);
            CaptureTimestamp = frame.SystemRelativeTime;
            Frames++;
            if (selectionTrace is { Count: < 32768 })
                selectionTrace.Add(new(selectionQpc != 0 ? selectionQpc : LastDequeuedAt, Frames,
                    1 + (candidate != null ? 1 : 0) + (third != null ? 1 : 0) - (reused ? 1 : 0),
                    third != null, decision, olderAgeTicks, CaptureTimestamp.Value.Ticks));
            return true;
        }
        finally
        {
            // Every dequeued frame belongs to this update until explicitly retained.
            // Timestamp/content access can throw during capture shutdown or device loss.
            try
            {
                if (third != null && !ReferenceEquals(third, retained))
                    third.Dispose();
            }
            finally
            {
                if (candidate != null && !ReferenceEquals(candidate, retained))
                    candidate.Dispose();
            }
        }
    }

    public void ReportSelectionTrace()
    {
        if (selectionTrace == null) return;
        if (arrivalTrace != null)
        {
            int count = Math.Min(Arrivals, arrivalTrace.Length);
            for (int i = 0; i < count; i++)
                Console.WriteLine($"Center callback: {i+1},{Volatile.Read(ref arrivalTrace[i])}");
        }
        Console.WriteLine($"Center frame trace: qpc_hz={Stopwatch.Frequency} (age and WGC timestamps in 100 ns ticks)");
        foreach (var row in selectionTrace)
            Console.WriteLine($"Center frame: {row.Qpc},{row.Sequence},{row.Dequeued},{(row.Displaced ? 1 : 0)},{row.Decision},{row.OlderAgeTicks},{row.SelectedTicks}");
        if (selectionTrace.Count == 32768) Console.WriteLine("Center frame trace reached its capacity.");
    }

    private readonly record struct SelectionSample(long Qpc, int Sequence, int Dequeued, bool Displaced,
        string Decision, long OlderAgeTicks, long SelectedTicks);

    public void Dispose()
    {
        item.Closed -= ItemClosed;
        pool.FrameArrived -= FrameArrived;
        retained?.Dispose();
        session.Dispose();
        pool.Dispose();
        ScaledView?.Dispose();
        Image.Dispose();
    }
}
