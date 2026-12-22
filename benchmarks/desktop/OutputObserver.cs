#nullable enable
using System.Diagnostics;
using System.IO.MemoryMappedFiles;
using System.Runtime.InteropServices;
using Vortice.Direct3D;
using Vortice.Direct3D11;
using Vortice.DXGI;
using Vortice.Mathematics;

internal static class OutputObserver
{
    internal sealed class Marker(string name, Point point, int red)
    {
        public readonly string Name = name;
        public readonly Point Point = point;
        private int lastId = -1;
        public int Fresh, Skips, Valid, Invalid;
        private long previousUpdate;
        public double LongestGapMs;
        public long GapStart, GapEnd;
        private int timestampedId, repeatUpdates;
        private long lastDesktopUpdate, maxDesktopInterval;
        public int GapFirstId, GapLastId, GapRepeatUpdates;
        public long GapMaxDesktopInterval;

        public bool Observe(int color, long update)
        {
            if (((color >> 16) & 255) != red)
            {
                Invalid++;
                return false;
            }
            int id = color & 0xffff;
            Valid++;
            if (update > lastDesktopUpdate)
            {
                if (lastDesktopUpdate > 0)
                    maxDesktopInterval = Math.Max(maxDesktopInterval, update - lastDesktopUpdate);
                if (id == lastId)
                    repeatUpdates++;
                lastDesktopUpdate = update;
            }
            if (id == lastId) return false;
            if (lastId >= 0) Skips += (id - lastId - 1) & 0xffff;
            if (update > 0)
            {
                if (previousUpdate > 0)
                {
                    double gap = Stopwatch.GetElapsedTime(previousUpdate, update).TotalMilliseconds;
                    if (gap > LongestGapMs)
                    {
                        LongestGapMs = gap;
                        GapStart = previousUpdate;
                        GapEnd = update;
                        GapFirstId = timestampedId;
                        GapLastId = id;
                        GapRepeatUpdates = repeatUpdates;
                        GapMaxDesktopInterval = maxDesktopInterval;
                    }
                }
                previousUpdate = update;
                timestampedId = id;
                repeatUpdates = 0;
                maxDesktopInterval = 0;
            }
            Fresh++;
            lastId = id;
            return true;
        }
    }

    public static int Measure(IDXGIAdapter1 adapter, Screen screen, int seconds, MemoryMappedViewAccessor? sourceTimes, List<Marker> markers)
    {
        D3D11.D3D11CreateDevice(adapter, DriverType.Unknown, DeviceCreationFlags.BgraSupport,
            [FeatureLevel.Level_11_0], out ID3D11Device device, out ID3D11DeviceContext context).CheckError();
        using var ownedDevice = device;
        using var ownedContext = context;
        using var duplicate = Duplicate(adapter, device, screen.DeviceName);
        var description = new Texture2DDescription
        {
            Width = (uint)markers.Count, Height = 1, ArraySize = 1, MipLevels = 1, Format = Format.B8G8R8A8_UNorm,
            SampleDescription = new(1, 0), Usage = ResourceUsage.Staging, CPUAccessFlags = CpuAccessFlags.Read
        };
        using var first = device.CreateTexture2D(description);
        using var second = device.CreateTexture2D(description);
        var write = first;
        var read = second;
        var pixels = markers.Select(marker => {
            var point = marker.Point;
            if (!new Rectangle(Point.Empty, screen.Bounds.Size).Contains(point))
                throw new ArgumentOutOfRangeException(nameof(markers));
            return new Box(point.X, point.Y, 0, point.X + 1, point.Y + 1, 1);
        }).ToArray();
        long startQpc = Stopwatch.GetTimestamp();
        long previousQpc = startQpc;
        bool profileCenter = Environment.GetEnvironmentVariable("VRM_PROFILE_CENTER_SELECTION") == "1";
        int accumulated = 0, busy = 0;
        bool primed = false;
        long previousDesktopUpdate = 0;
        int previousCoalesced = 0;
        var latencies = new List<double>();
        var intervalLatencies = new List<double>();
        List<double>? pendingLatencies = null;
        int reportedIntervals = 0;
        string? tracePath = Environment.GetEnvironmentVariable("VRM_FRAME_TIMING_TRACE");
        var trace = tracePath == null ? null : new List<(long SourceTick, long UpdateTick)>();
        int warmup = Environment.GetEnvironmentVariable("VRM_BENCH_OBSERVER_WARMUP") == "1" ? 5 : 0;
        double previous = 0;
        while (Stopwatch.GetElapsedTime(startQpc).TotalSeconds < seconds + warmup)
        {
            var result = duplicate.AcquireNextFrame(50, out var info, out var resource);
            if (result != Vortice.DXGI.ResultCode.WaitTimeout)
            {
                result.CheckError();
                try
                {
                    using (resource)
                    using (var texture = resource.QueryInterface<ID3D11Texture2D>())
                        for (int i = 0; i < pixels.Length; i++)
                            context.CopySubresourceRegion(write, 0, (uint)i, 0, 0, texture, 0, pixels[i]);
                    context.Flush(); // This independent D3D device has no Present call to submit the copy.
                    if (primed)
                    {
                        // Charge loss to the interval consuming this staging texture's markers.
                        accumulated += previousCoalesced;
                        var status = context.Map(read, 0, MapMode.Read, Vortice.Direct3D11.MapFlags.DoNotWait, out var mapped);
                        if (status == Vortice.DXGI.ResultCode.WasStillDrawing) busy++;
                        else
                        {
                            status.CheckError();
                            try
                            {
                                for (int i = 0; i < markers.Count; i++)
                                {
                                    int color = Marshal.ReadInt32(mapped.DataPointer, i * sizeof(int));
                                    if (!markers[i].Observe(color, previousDesktopUpdate) || i != 0 || sourceTimes == null || previousDesktopUpdate <= 0)
                                        continue;
                                    long submitted = sourceTimes.ReadInt64((color & 0xffff) * sizeof(long));
                                    if (previous >= warmup && submitted > 0 && submitted <= previousDesktopUpdate)
                                    {
                                        intervalLatencies.Add(Stopwatch.GetElapsedTime(submitted, previousDesktopUpdate).TotalMilliseconds);
                                        trace?.Add((submitted, previousDesktopUpdate));
                                    }
                                }
                            }
                            finally { context.Unmap(read, 0); }
                        }
                    }
                    (read, write) = (write, read);
                    previousDesktopUpdate = info.LastPresentTime;
                    previousCoalesced = info.AccumulatedFrames > 1 ? (int)info.AccumulatedFrames - 1 : 0;
                    primed = true;
                }
                finally { duplicate.ReleaseFrame().CheckError(); }
            }
            long nowQpc = Stopwatch.GetTimestamp();
            double now = Stopwatch.GetElapsedTime(startQpc, nowQpc).TotalSeconds;
            if (now - previous >= 1)
            {
                // Match verify.py's [1:-1] complete output intervals. Keep the
                // latest interval pending so the final boundary is excluded;
                // partial intervals are never included in latency percentiles.
                if (previous >= warmup)
                {
                    if (pendingLatencies != null) latencies.AddRange(pendingLatencies);
                    pendingLatencies = reportedIntervals++ == 0 ? null : intervalLatencies;
                }
                intervalLatencies = new List<double>();
                foreach (var marker in markers)
                {
                    if (previous >= warmup)
                    {
                        double rate = marker.Fresh * (double)Stopwatch.Frequency / (nowQpc - previousQpc);
                        Console.WriteLine(FormattableString.Invariant($"{marker.Name} observation: {rate:R} unique IDs/s, {marker.Skips} skipped IDs, {marker.Valid} valid samples, {accumulated} accumulated updates, {busy} readback misses, {marker.Invalid} invalid samples, longest gap {marker.LongestGapMs:F2} ms, window {now - previous:F4} s."));
                        if (profileCenter && marker == markers[0])
                            Console.WriteLine($"Center desktop window: {previousQpc},{nowQpc},{marker.Fresh},{marker.Skips},{accumulated},{busy},{marker.Invalid}");
                        if (marker.LongestGapMs >= 30)
                        {
                            Console.WriteLine($"{marker.Name} desktop gap QPC: {marker.GapStart},{marker.GapEnd}; frequency {Stopwatch.Frequency}.");
                            if (marker == markers[0] && sourceTimes != null)
                            {
                                long firstSubmit = sourceTimes.ReadInt64(marker.GapFirstId * sizeof(long));
                                long lastSubmit = sourceTimes.ReadInt64(marker.GapLastId * sizeof(long));
                                Console.WriteLine($"Output gap frames: IDs {marker.GapFirstId},{marker.GapLastId}; source submit QPC {firstSubmit},{lastSubmit}; repeated desktop updates {marker.GapRepeatUpdates}; longest observed desktop-update interval QPC {marker.GapMaxDesktopInterval}.");
                            }
                        }
                    }
                    marker.LongestGapMs = 0;
                    marker.Fresh = marker.Skips = marker.Valid = marker.Invalid = 0;
                }
                previous = now;
                previousQpc = nowQpc;
                accumulated = busy = 0;
            }
        }
        if (latencies.Count > 0)
        {
            latencies.Sort();
            double Percentile(double fraction) => latencies[(int)Math.Ceiling(latencies.Count * fraction) - 1];
            Console.WriteLine($"Source Present call to desktop update: p50 {Percentile(.5):F2} ms, p95 {Percentile(.95):F2} ms ({latencies.Count} matched frame IDs).");
        }
        if (trace != null)
        {
            using var writer = File.CreateText(tracePath!);
            writer.WriteLine(Stopwatch.Frequency);
            foreach (var (source, update) in trace) writer.WriteLine($"{source},{update}");
        }
        return 0;
    }

    // Sample a small patch of an existing application without creating a
    // benchmark window or moving focus. Static artwork naturally repeats.
    public static int MeasureContent(IDXGIAdapter1 adapter, Screen screen, int seconds, Point origin)
    {
        const int size = 96;
        if (!new Rectangle(Point.Empty, screen.Bounds.Size).Contains(new Rectangle(origin, new System.Drawing.Size(size, size))))
            throw new ArgumentOutOfRangeException(nameof(origin));
        D3D11.D3D11CreateDevice(adapter, DriverType.Unknown, DeviceCreationFlags.BgraSupport,
            [FeatureLevel.Level_11_0], out ID3D11Device device, out ID3D11DeviceContext context).CheckError();
        using var ownedDevice = device;
        using var ownedContext = context;
        using var duplicate = Duplicate(adapter, device, screen.DeviceName);
        using var patch = device.CreateTexture2D(new Texture2DDescription {
            Width = size, Height = size, ArraySize = 1, MipLevels = 1, Format = Format.B8G8R8A8_UNorm,
            SampleDescription = new(1, 0), Usage = ResourceUsage.Staging, CPUAccessFlags = CpuAccessFlags.Read
        });
        var box = new Box(origin.X, origin.Y, 0, origin.X + size, origin.Y + size, 1);
        var previous = new byte[size * size * 4];
        var current = new byte[previous.Length];
        long lastChange = 0;
        int updates = 0, changes = 0, missed = 0;
        var gaps = new List<double>();
        var clock = Stopwatch.StartNew();
        while (clock.Elapsed.TotalSeconds < seconds)
        {
            var result = duplicate.AcquireNextFrame(50, out var info, out var resource);
            if (result == Vortice.DXGI.ResultCode.WaitTimeout) continue;
            result.CheckError();
            try
            {
                using (resource)
                {
                    if (info.LastPresentTime == 0) continue;
                    using var texture = resource.QueryInterface<ID3D11Texture2D>();
                    context.CopySubresourceRegion(patch, 0, 0, 0, 0, texture, 0, box);
                }
                var mapped = context.Map(patch, 0, MapMode.Read, Vortice.Direct3D11.MapFlags.None);
                try
                {
                    for (int y = 0; y < size; y++)
                        Marshal.Copy(mapped.DataPointer + (int)mapped.RowPitch * y, current, y * size * 4, size * 4);
                }
                finally { context.Unmap(patch, 0); }
                updates++;
                missed += Math.Max(0, (int)info.AccumulatedFrames - 1);
                if (lastChange == 0 || !current.AsSpan().SequenceEqual(previous))
                {
                    if (lastChange != 0) gaps.Add(Stopwatch.GetElapsedTime(lastChange, info.LastPresentTime).TotalMilliseconds);
                    lastChange = info.LastPresentTime;
                    changes++;
                }
                (current, previous) = (previous, current);
            }
            finally { duplicate.ReleaseFrame().CheckError(); }
        }
        gaps.Sort();
        Console.WriteLine($"{screen.DeviceName} at {origin}: {updates} updates, {changes} patch changes, {missed} coalesced in {clock.Elapsed.TotalSeconds:F2}s");
        if (gaps.Count > 0)
            Console.WriteLine($"Change interval p50 {gaps[gaps.Count / 2]:F2}, p95 {gaps[(int)((gaps.Count - 1) * .95)]:F2}, max {gaps[^1]:F2} ms");
        return 0;
    }

    private static IDXGIOutputDuplication Duplicate(IDXGIAdapter1 adapter, ID3D11Device device, string name)
    {
        for (uint i = 0; adapter.EnumOutputs(i, out var output).Success; i++)
        {
            using (output)
            {
                if (output.Description.DeviceName != name) continue;
                using var modern = output.QueryInterface<IDXGIOutput1>();
                return modern.DuplicateOutput(device);
            }
        }
        throw new InvalidOperationException($"Output disappeared: {name}");
    }
}



