using System.Diagnostics;
using System.Text.Json;

namespace Vrm;

internal sealed class GpuFailureTrace
{
    private readonly record struct Sample(long Qpc, int Presents, int CenterPresents, int Arrivals,
        int Copies, int Superseded, int PendingSources, int SlotTimeouts, double PeakPresentMs);

    private readonly Sample[] history = new Sample[64];
    private int cursor, count;
    private double peakPresentMs;
    public string Stage = "initialize";
    public string? Adapter;
    public long AdapterLuid;
    public int Source = -1;
    public uint QueueLimit;
    public int SlotTimeouts;
    public long LastSubmit;
    public long LastReturn;

    public void Presented(long returned)
    {
        LastReturn = returned;
        peakPresentMs = Math.Max(peakPresentMs, Stopwatch.GetElapsedTime(LastSubmit, returned).TotalMilliseconds);
    }

    public void SampleCounters(int presents, int centerPresents, List<PaneCapture> panes)
    {
        int arrivals = 0, copies = 0, superseded = 0, pending = 0;
        foreach (var pane in panes)
        {
            arrivals += pane.Arrivals;
            copies += pane.Frames;
            superseded += pane.Superseded;
            if (pane.HasPendingFrame) pending++;
        }
        history[cursor] = new(Stopwatch.GetTimestamp(), presents, centerPresents, arrivals, copies,
            superseded, pending, SlotTimeouts, peakPresentMs);
        cursor = (cursor + 1) % history.Length;
        count = Math.Min(count + 1, history.Length);
        peakPresentMs = 0;
    }

    public void Save(int reason, Exception error, Size size, string display, int sources, bool windowMode,
        List<PaneCapture> panes, string? directory = null)
    {
        try
        {
            directory ??= Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "VRM", "gpu-failures");
            var folder = Directory.CreateDirectory(directory);
            var utc = DateTime.UtcNow;
            var path = Path.Combine(directory, $"device-{utc:yyyyMMdd-HHmmss-fffffff}-{Environment.ProcessId}.json");
            var report = new
            {
                Utc = utc, Environment.ProcessId, Qpc = Stopwatch.GetTimestamp(), QpcHz = Stopwatch.Frequency,
                DeviceReason = $"0x{reason:X8}", Operation = $"0x{(error.InnerException ?? error).HResult:X8}",
                Stage, Source, Adapter, AdapterLuid, display, size.Width, size.Height, sources, windowMode, QueueLimit,
                LastSubmit, LastReturn, SlotTimeouts,
                Captures = panes.Select(pane => new { pane.Layout.Screen.DeviceName, pane.Arrivals, pane.Frames,
                    pane.Superseded, pane.RetainedForNextPresent, pane.LastDequeuedAt, pane.HasPendingFrame }),
                Samples = Enumerable.Range(0, count).Select(index => history[(cursor + history.Length - count + index) % history.Length])
            };
            using (var file = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                JsonSerializer.Serialize(file, report);
            Console.Error.WriteLine($"GPU failure trace: {path}");
            foreach (var old in folder.EnumerateFiles("device-????????-??????-???????-*.json")
                .OrderByDescending(file => file.Name, StringComparer.Ordinal).Skip(8))
                old.Delete();
        }
        catch (Exception failure)
        {
            try { Console.Error.WriteLine($"GPU trace unavailable: {failure.Message}"); }
            catch (IOException) { }
        }
    }
}
