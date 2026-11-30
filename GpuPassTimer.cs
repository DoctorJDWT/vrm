using System.Runtime.InteropServices;
using Vortice.Direct3D11;

namespace Vrm;

// Optional, one sampled present per second. Never flush or wait for a query.
internal sealed class GpuPassTimer(ID3D11Device device) : IDisposable
{
    [StructLayout(LayoutKind.Sequential)]
    private struct Clock { public ulong Frequency; public int Disjoint; }
    private readonly ID3D11Query clock = device.CreateQuery(new(QueryType.TimestampDisjoint, QueryFlags.None));
    private readonly ID3D11Query start = device.CreateQuery(new(QueryType.Timestamp, QueryFlags.None));
    private readonly ID3D11Query middle = device.CreateQuery(new(QueryType.Timestamp, QueryFlags.None));
    private readonly ID3D11Query end = device.CreateQuery(new(QueryType.Timestamp, QueryFlags.None));
    private readonly TimingHistogram background = new(), panes = new();
    private bool pending, active;
    private double next;

    public void Begin(ID3D11DeviceContext context, double now)
    {
        if (now < next) return;
        if (pending)
        {
            if (!TryRead(context, clock, out Clock timing) || !TryRead(context, start, out ulong a) ||
                !TryRead(context, middle, out ulong b) || !TryRead(context, end, out ulong c)) return;
            if (timing.Disjoint == 0 && timing.Frequency > 0 && a <= b && b <= c)
            {
                background.Add((b-a)*1000.0/timing.Frequency);
                panes.Add((c-b)*1000.0/timing.Frequency);
            }
            pending = false;
        }
        next = now + 1;
        context.Begin(clock);
        context.End(start);
        active = true;
    }

    public void BackgroundFinished(ID3D11DeviceContext context)
    {
        if (active) context.End(middle);
    }

    public void End(ID3D11DeviceContext context)
    {
        if (!active) return;
        context.End(end);
        context.End(clock);
        active = false;
        pending = true;
    }

    private static unsafe bool TryRead<T>(ID3D11DeviceContext context, ID3D11Query query, out T value) where T : unmanaged
    {
        T data = default;
        var result = context.GetData(query, (nint)(&data), (uint)sizeof(T), AsyncGetDataFlags.DoNotFlush);
        result.CheckError();
        value = data;
        return result.Code == 0;
    }

    public void Dispose()
    {
        Console.WriteLine($"GPU pass samples: {background.Count}, background p95 {background.Percentile(.95):F3} ms, panes p95 {panes.Percentile(.95):F3} ms.");
        end.Dispose();
        middle.Dispose();
        start.Dispose();
        clock.Dispose();
    }
}
