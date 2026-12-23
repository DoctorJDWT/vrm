using System.Runtime.InteropServices;
using Vrm;

internal static class RecoveryChecks
{
    private sealed class Clock : TimeProvider
    {
        private long ticks;
        public override long TimestampFrequency => TimeSpan.TicksPerSecond;
        public override long GetTimestamp() => ticks;
        public void Advance(int seconds) => ticks += TimeSpan.FromSeconds(seconds).Ticks;
    }

    internal static void Run()
    {
        CheckTrace();
        CheckPoseReuse();
        var denied = new UnauthorizedAccessException();
        Require(!ProjectionRenderer.CanRecover(denied, false) && ProjectionRenderer.CanRecover(denied, true),
            "only retry access denial after display loss");
        int desktopChecks = 0, renders = 0;
        var recovery = ProjectionRecovery.Run(default, () => 0, (_, present) =>
        {
            renders++;
            if (renders == 1) { present(); throw denied; }
            present();
        }, desktopAvailable: () => ++desktopChecks != 2);
        Require(recovery == null && renders == 2 && desktopChecks == 3, "skip recreation on secure desktop");
        var clock = new Clock();
        int attempts = 0;
        static Exception InvalidCall() => new COMException("Invalid call", unchecked((int)0x887A0001));
        var result = ProjectionRecovery.Run(default, () => 0, (_, ready) =>
        {
            attempts++;
            Require(attempts <= 3, "retry budget exhausted");
            ready();
            clock.Advance(4);
            throw InvalidCall();
        }, clock);
        Require(attempts == 3 && result is { RestartWorkspace: true } &&
            result.Message.Contains("could not recover"), "repeated one-frame attempts");

        attempts = 0;
        result = ProjectionRecovery.Run(default, () => 0, (_, _) =>
        {
            attempts++;
            throw InvalidCall();
        }, clock);
        Require(attempts == 1 && result is { RestartWorkspace: false } &&
            result.Message.Contains("Invalid call"), "startup error");

        attempts = 0;
        result = ProjectionRecovery.Run(default, () => 0, (_, _) =>
        {
            attempts++;
            clock.Advance(10);
            throw new DisplayUnavailableException("Startup display moved", layoutChanged: true);
        }, clock);
        Require(attempts == 2 && result is { RestartWorkspace: true }, "layout lost before first present");

        int generation = 0;
        attempts = 0;
        result = ProjectionRecovery.Run(default, () => generation, (displayChanged, ready) =>
        {
            attempts++;
            Require(!displayChanged(), "fresh display generation");
            if (attempts == 1)
            {
                generation++;
                Require(displayChanged(), "display change during startup");
                throw InvalidCall();
            }
            ready();
            if (attempts == 2)
            {
                clock.Advance(20);
                throw InvalidCall();
            }
        }, clock);
        Require(attempts == 3 && result == null, "independent outage after stable recovery");

        using var power = new ProjectionPower();
        attempts = 0;
        result = ProjectionRecovery.Run(default, () => 0, (_, ready) =>
        {
            attempts++;
            if (attempts == 1)
            {
                ready();
                throw new DisplayUnavailableException("Display gone");
            }
            if (attempts == 2)
            {
                power.Suspend();
                clock.Advance(120);
                power.Resume();
                throw new DisplayUnavailableException("Display still enumerating");
            }
            ready();
        }, clock, power);
        Require(attempts == 3 && result == null, "sleep during recovery leaves a fresh retry budget");

        using var stop = new CancellationTokenSource();
        power.Suspend();
        attempts = 0;
        stop.CancelAfter(50);
        result = ProjectionRecovery.Run(stop.Token, () => 0, (_, _) => attempts++, clock, power);
        Require(stop.IsCancellationRequested && attempts == 0 && result == null, "stop while suspended");
        Console.WriteLine("Projection recovery deadline, startup, independent outages, sleep and cancellation passed.");
    }

    private static void CheckPoseReuse()
    {
        float[] buffer = [1, 2, 3];
        var first = ProjectionPose.Select(null, ref buffer, default);
        first.Panes.CopyTo(buffer, 0);
        Require(ReferenceEquals(first, ProjectionPose.Select(first, ref buffer, default)), "duplicate pose");
        var moved = ProjectionPose.Select(first, ref buffer, System.Numerics.Vector4.One);
        Require(moved.Viewer != first.Viewer && moved.Panes == first.Panes, "viewer-only change");
        buffer[0] = 4;
        var changed = ProjectionPose.Select(moved, ref buffer, moved.Viewer);
        Require(changed.Panes[0] == 4 && first.Panes[0] == 1 && buffer != changed.Panes, "published pose ownership");
    }

    private static void CheckTrace()
    {
        var trace = new GpuFailureTrace { Stage = "present", SlotTimeouts = 3 };
        List<PaneCapture> panes = [];
        trace.SampleCounters(0, 0, panes);
        long before = GC.GetAllocatedBytesForCurrentThread();
        for (int frame = 1; frame <= 100; frame++)
        {
            trace.LastSubmit = System.Diagnostics.Stopwatch.GetTimestamp();
            trace.Presented(trace.LastSubmit + 1);
            trace.SampleCounters(frame, frame, panes);
        }
        Require(GC.GetAllocatedBytesForCurrentThread() == before, "trace allocated on hot path");
        var folder = Directory.CreateTempSubdirectory("vrm-trace-");
        try
        {
            var error = new COMException("synthetic", unchecked((int)0x887A0005));
            void Save(string directory) => trace.Save(unchecked((int)0x887A0006), error,
                new Size(7680, 4320), "test", 6, false, panes, directory);
            for (int count = 0; count < 9; count++) Save(folder.FullName);
            var files = folder.GetFiles("*.json");
            Require(files.Length == 8, "trace file limit");
            using var report = System.Text.Json.JsonDocument.Parse(File.ReadAllText(files[0].FullName));
            var root = report.RootElement;
            var samples = root.GetProperty("Samples");
            Require(root.GetProperty("DeviceReason").GetString() == "0x887A0006" &&
                root.GetProperty("Operation").GetString() == "0x887A0005" &&
                root.GetProperty("Stage").GetString() == "present", "device failure metadata");
            Require(samples.GetArrayLength() == 64 && samples[0].GetProperty("Presents").GetInt32() == 37 &&
                samples[63].GetProperty("Presents").GetInt32() == 100, "trace wraparound");
            Save(files[0].FullName);
        }
        finally
        {
            foreach (var file in folder.GetFiles()) file.Delete();
            folder.Delete();
        }
        Console.WriteLine("GPU trace allocation, retention, failure isolation and sample ordering passed.");
    }

    private static void Require(bool condition, string operation)
    {
        if (!condition) throw new InvalidOperationException($"Recovery check failed: {operation}.");
    }
}
