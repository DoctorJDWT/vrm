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

    private static void Require(bool condition, string operation)
    {
        if (!condition) throw new InvalidOperationException($"Recovery check failed: {operation}.");
    }
}
