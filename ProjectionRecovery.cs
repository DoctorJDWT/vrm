namespace Vrm;

internal static class ProjectionRecovery
{
    private static readonly TimeSpan RecoveryWindow = TimeSpan.FromSeconds(8);
    private static readonly TimeSpan RetryDelay = TimeSpan.FromMilliseconds(350);

    internal static string? Run(CancellationToken stop, Func<int> displayGeneration,
        Action<Func<bool>, Action> render, TimeProvider? clock = null)
    {
        clock ??= TimeProvider.System;
        long? firstFailure = null;
        bool hasPresented = false;
        while (!stop.IsCancellationRequested)
        {
            int generation = displayGeneration();
            bool DisplayChanged() => generation != displayGeneration();
            long? firstPresent = null;
            try
            {
                render(DisplayChanged, () =>
                {
                    hasPresented = true;
                    if (firstPresent is null && firstFailure.HasValue)
                        Console.WriteLine("Projection presented after reconnecting.");
                    firstPresent ??= clock.GetTimestamp();
                });
                return null;
            }
            catch (Exception failure)
            {
                if (stop.IsCancellationRequested) return null;
                if (!ProjectionRenderer.CanRecover(failure, hasPresented || firstFailure.HasValue || DisplayChanged()))
                    return failure.ToString();

                // A single successful present followed by another device loss is the same outage.
                long now = clock.GetTimestamp();
                if (firstPresent is long ready && clock.GetElapsedTime(ready, now) >= RecoveryWindow)
                    firstFailure = null;
                firstFailure ??= now;
                var remaining = RecoveryWindow - clock.GetElapsedTime(firstFailure.Value, now);
                string TimedOut() => $"Projection could not recover after a display change. {failure}";
                if (remaining <= TimeSpan.Zero) return TimedOut();
                Console.Error.WriteLine($"Reconnecting projection: {failure.Message} (0x{failure.HResult:X8})");
                if (stop.WaitHandle.WaitOne(remaining < RetryDelay ? remaining : RetryDelay)) return null;
                if (clock.GetElapsedTime(firstFailure.Value) >= RecoveryWindow) return TimedOut();
            }
        }
        return null;
    }
}
