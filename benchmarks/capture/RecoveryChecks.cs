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
        string? result = ProjectionRecovery.Run(default, () => 0, (_, ready) =>
        {
            attempts++;
            Require(attempts <= 3, "retry budget exhausted");
            ready();
            clock.Advance(4);
            throw InvalidCall();
        }, clock);
        Require(attempts == 3 && result?.Contains("could not recover") == true, "repeated one-frame attempts");

        attempts = 0;
        result = ProjectionRecovery.Run(default, () => 0, (_, _) =>
        {
            attempts++;
            throw InvalidCall();
        }, clock);
        Require(attempts == 1 && result?.Contains("Invalid call") == true, "startup error");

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

        using var stop = new CancellationTokenSource();
        attempts = 0;
        result = ProjectionRecovery.Run(stop.Token, () => 0, (_, _) =>
        {
            attempts++;
            stop.CancelAfter(50);
            throw new DisplayUnavailableException("Display gone");
        }, clock);
        Require(stop.IsCancellationRequested && attempts == 1 && result == null, "stop during reconnect");
        Console.WriteLine("Projection recovery deadline, startup, independent outages and cancellation passed.");
    }

    private static void Require(bool condition, string operation)
    {
        if (!condition) throw new InvalidOperationException($"Recovery check failed: {operation}.");
    }
}
