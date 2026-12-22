using System.Diagnostics;
using System.Runtime.InteropServices;
using Vortice.Direct3D11;
using Vortice.DXGI;
using Vortice.Mathematics;

namespace Vrm;

// Only enabled for DesktopMotion benchmarks. Read two source pixels asynchronously.
internal sealed class MotionProbe(ID3D11Device device, List<(int Id, long Submit)>? markerTrace) : IDisposable
{
    private readonly ID3D11Texture2D[] ring = Enumerable.Range(0, 4)
        .Select(_ => device.CreateTexture2D(new Texture2DDescription
        {
            Width = 2, Height = 1, ArraySize = 1, MipLevels = 1, Format = Format.B8G8R8A8_UNorm,
            SampleDescription = new(1, 0), Usage = ResourceUsage.Staging, CPUAccessFlags = CpuAccessFlags.Read
        })).ToArray();
    private readonly long[] times = new long[4];
    private readonly double[] ages = new double[4];
    private readonly List<double> uniqueAges = new(256);
    private int slot;
    private int lastId = -1;
    private long lastChange;
    private int count, missing, busy, invalid;
    public int UniqueIds => count;
    public int SkippedIds => missing;
    public int BusyReadbacks => busy;
    public int InvalidSamples => invalid;
    public int FirstChangedId { get; private set; } = -1;
    public int LastChangedId => count == 0 ? -1 : lastId;
    private double longestGap;
    private long gapStart, gapEnd;

    public void Presented(ID3D11DeviceContext context, ID3D11Texture2D center, long submit, TimeSpan? captureTime)
    {
        if (times[slot] != 0)
        {
            var result = context.Map(ring[slot], 0, MapMode.Read, Vortice.Direct3D11.MapFlags.DoNotWait, out var mapped);
            if (result == Vortice.DXGI.ResultCode.WasStillDrawing) { busy++; return; }
            result.CheckError();
            try
            {
                int id = Marshal.ReadInt32(mapped.DataPointer) & 0xffff;
                if ((Marshal.ReadInt32(mapped.DataPointer, 4) & 0xffffff) != 0x304d53)
                {
                    invalid++;
                    lastId = -1;
                    lastChange = 0;
                }
                else if (id != lastId)
                {
                    if (markerTrace is { Count: < 32768 }) markerTrace.Add((id, times[slot]));
                    if (count == 0) FirstChangedId = id;
                    count++;
                    if (ages[slot] >= 0) uniqueAges.Add(ages[slot]);
                    if (lastId >= 0)
                    {
                        missing += (id - lastId - 1) & 0xffff;
                        double gap = Stopwatch.GetElapsedTime(lastChange, times[slot]).TotalMilliseconds;
                        if (gap > longestGap)
                        {
                            longestGap = gap;
                            gapStart = lastChange;
                            gapEnd = times[slot];
                        }
                    }
                    lastId = id;
                    lastChange = times[slot];
                }
            }
            finally { context.Unmap(ring[slot], 0); }
        }
        context.CopySubresourceRegion(ring[slot], 0, 0, 0, 0, center, 0, new Box(116, 116, 0, 118, 117, 1));
        ages[slot] = captureTime.HasValue
            ? (Stopwatch.GetElapsedTime(0, submit) - captureTime.Value).TotalMilliseconds : -1;
        times[slot] = submit;
        slot = (slot + 1) % ring.Length;
    }

    public void Report(double seconds)
    {
        if (count != 0 || lastId >= 0)
        {
            uniqueAges.Sort();
            double p95 = uniqueAges.Count > 0 ? uniqueAges[(int)Math.Ceiling(.95 * uniqueAges.Count) - 1] : double.NaN;
            Console.WriteLine($"Motion verification: {count / seconds:F1} unique IDs/s, {missing} skipped IDs, longest gap {longestGap:F2} ms, {busy} readback misses, capture-to-submit p95 {p95:F2} ms, window {seconds:F4} s.");
            if (longestGap >= 30)
                Console.WriteLine($"Center projector gap QPC: {gapStart},{gapEnd}.");
        }
        uniqueAges.Clear();
        FirstChangedId = -1;
        count = missing = busy = invalid = 0;
        longestGap = 0;
    }

    public void Dispose()
    {
        foreach (var texture in ring) texture.Dispose();
    }
}
