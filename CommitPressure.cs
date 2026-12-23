using System.Runtime.InteropServices;

namespace Vrm;

internal sealed class CommitPressure
{
    private long nextSample;
    private int limit;

    internal static int SideLimit(double fraction, double remainingGiB, int previous)
    {
        double capacity = remainingGiB / Math.Max(1e-6, 1 - fraction);
        if (fraction >= .90 || remainingGiB <= Math.Min(12, capacity * .15)) return 15;
        if (fraction >= .80 || remainingGiB <= Math.Min(24, capacity * .25)) return 30;
        if (previous != 0 && (fraction >= .75 || remainingGiB <= Math.Min(28, capacity * .30))) return 30;
        return 0;
    }

    public int Sample()
    {
        long now = Environment.TickCount64;
        if (now < nextSample) return limit;
        nextSample = now + 1000;
        if (!GetPerformanceInfo(out var info, Marshal.SizeOf<PerformanceInfo>()) || info.Limit == 0) return limit;
        double fraction = (double)info.Total / info.Limit;
        double remaining = ((double)info.Limit - info.Total) * info.PageSize / (1L << 30);
        int next = SideLimit(fraction, remaining, limit);
        if (next != limit)
            Console.WriteLine($"Commit {fraction:P1}, {remaining:F1} GiB left; pressure side limit: {next} (0 = off).");
        return limit = next;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct PerformanceInfo
    {
        public uint Size;
        public nuint Total, Limit, Peak, Physical, Available, Cache, Kernel, Paged, Nonpaged, PageSize;
        public uint Handles, Processes, Threads;
    }

    [DllImport("psapi.dll")]
    private static extern bool GetPerformanceInfo(out PerformanceInfo info, int size);
}
