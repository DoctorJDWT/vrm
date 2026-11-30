using System.Diagnostics;
using System.Runtime.InteropServices;
using Vortice.Direct3D;
using Vortice.Direct3D11;
using Vortice.DXGI;
using Vortice.Mathematics;

internal static unsafe class Program
{
    private const int BatchSize = 32;
    [StructLayout(LayoutKind.Sequential)]
    private struct TimestampClock
    {
        public ulong Frequency;
        public int Disjoint;
    }

    private static void Main(string[] args)
    {
        using var factory = DXGI.CreateDXGIFactory1<IDXGIFactory1>();
        string requested = args.Length == 1 ? args[0] : "RTX 5090";
        for (uint i = 0; factory.EnumAdapters1(i, out var adapter).Success; i++)
        {
            using (adapter)
            {
                if (!adapter.Description1.Description.Contains(requested, StringComparison.OrdinalIgnoreCase))
                    continue;
                D3D11.D3D11CreateDevice(adapter, DriverType.Unknown, DeviceCreationFlags.BgraSupport,
                    [FeatureLevel.Level_11_0], out ID3D11Device device, out ID3D11DeviceContext context).CheckError();
                using (device)
                using (context)
                    Run(device, context);
                return;
            }
        }
        throw new InvalidOperationException($"Adapter containing {requested} is unavailable.");
    }

    private static void Run(ID3D11Device device, ID3D11DeviceContext context)
    {
        ID3D11Texture2D Texture(uint width, uint height, BindFlags bind = BindFlags.None) =>
            device.CreateTexture2D(new Texture2DDescription
            {
                Width = width, Height = height, ArraySize = 1, MipLevels = 1, Format = Format.B8G8R8A8_UNorm,
                SampleDescription = new(1, 0), BindFlags = bind
            });
        using var output = Texture(7680, 4320, BindFlags.RenderTarget);
        using var target = device.CreateRenderTargetView(output);
        uint[] widths = [3776, 1600, 1600], heights = [2124, 900, 900];
        uint[] x = [1952, 176, 5904], y = [1098, 1710, 1710];
        var sources = widths.Select((width, i) => Texture(width, heights[i])).ToArray();
        var cached = widths.Select((width, i) => Texture(width, heights[i])).ToArray();
        var starts = Enumerable.Range(0, BatchSize).Select(_ => device.CreateQuery(new(QueryType.Timestamp, QueryFlags.None))).ToArray();
        var ends = Enumerable.Range(0, BatchSize).Select(_ => device.CreateQuery(new(QueryType.Timestamp, QueryFlags.None))).ToArray();
        using var disjoint = device.CreateQuery(new(QueryType.TimestampDisjoint, QueryFlags.None));
        try
        {
            for (int p = 0; p < sources.Length; p++)
            {
                var pixels = new uint[widths[p] * heights[p]];
                uint state = 42 + (uint)p;
                for (int i = 0; i < pixels.Length; i++)
                {
                    state ^= state << 13;
                    state ^= state >> 17;
                    state ^= state << 5;
                    pixels[i] = state;
                }
                fixed (uint* pixel = pixels)
                    context.UpdateSubresource(sources[p], 0, null, (nint)pixel, widths[p] * 4, 0);
            }
            var cpuSamples = new List<double>(384);
            var gpuSamples = new List<double>(384);
            var duration = new double[BatchSize];
            var black = new Color4(0f, 0f, 0f, 1f);
            for (int batch = 0; batch < 14; batch++)
            {
                context.Begin(disjoint);
                for (int f = 0; f < BatchSize; f++)
                {
                    context.End(starts[f]);
                    long start = Stopwatch.GetTimestamp();
                    for (int p = 0; p < sources.Length; p++)
                        context.CopySubresourceRegion(cached[p], 0, 0, 0, 0, sources[p], 0);
                    context.ClearRenderTargetView(target, black);
                    for (int p = 0; p < sources.Length; p++)
                        context.CopySubresourceRegion(output, 0, x[p], y[p], 0, cached[p], 0);
                    duration[f] = Stopwatch.GetElapsedTime(start).TotalMilliseconds;
                    context.End(ends[f]);
                }
                context.End(disjoint);
                context.Flush();
                var clock = Read<TimestampClock>(context, disjoint);
                if (batch < 2 || clock.Disjoint != 0 || clock.Frequency == 0)
                    continue;
                for (int f = 0; f < BatchSize; f++)
                {
                    ulong a = Read<ulong>(context, starts[f]), b = Read<ulong>(context, ends[f]);
                    if (b < a)
                        continue;
                    cpuSamples.Add(duration[f]);
                    gpuSamples.Add((b - a) * 1000.0 / clock.Frequency);
                }
            }
            Report("8K CPU submission", cpuSamples);
            Report("8K GPU timestamps", gpuSamples);
        }
        finally
        {
            foreach (var texture in sources.Concat(cached)) texture.Dispose();
            foreach (var query in starts.Concat(ends)) query.Dispose();
        }
    }

    private static T Read<T>(ID3D11DeviceContext context, ID3D11Query query) where T : unmanaged
    {
        T value = default;
        long start = Stopwatch.GetTimestamp();
        while (Stopwatch.GetElapsedTime(start).TotalSeconds < 5)
        {
            var result = context.GetData(query, (nint)(&value), (uint)sizeof(T), AsyncGetDataFlags.DoNotFlush);
            result.CheckError();
            if (result.Code == 0)
                return value;
            Thread.Sleep(1);
        }
        throw new TimeoutException("GPU timestamp query timed out.");
    }

    private static void Report(string label, List<double> samples)
    {
        samples.Sort();
        double At(double percentile) => samples[(int)Math.Ceiling(samples.Count * percentile) - 1];
        Console.WriteLine($"{label}: p50 {At(.50):F4} ms, p95 {At(.95):F4} ms, p99 {At(.99):F4} ms ({samples.Count} samples).");
    }
}
