namespace Vrm;

internal sealed class ProjectionPower : IDisposable
{
    private readonly ManualResetEvent awake = new(true);
    private int resumeGeneration;

    internal WaitHandle Awake => awake;
    internal int ResumeGeneration => Volatile.Read(ref resumeGeneration);
    internal void Suspend() => awake.Reset();
    internal void Resume()
    {
        Interlocked.Increment(ref resumeGeneration);
        awake.Set();
    }
    public void Dispose() => awake.Dispose();
}

internal static class ProjectionRecovery
{
    internal sealed record Failure(string Message, bool RestartWorkspace = false);

    private static readonly TimeSpan RecoveryWindow = TimeSpan.FromSeconds(8);
    private static readonly TimeSpan RetryDelay = TimeSpan.FromMilliseconds(350);

    internal static Failure? Run(CancellationToken stop, Func<int> displayGeneration,
        Action<Func<bool>, Action> render, TimeProvider? clock = null, ProjectionPower? power = null,
        Func<bool>? desktopAvailable = null)
    {
        clock ??= TimeProvider.System;
        long? firstFailure = null;
        Exception? lastFailure = null;
        bool hasPresented = false;
        int startingGeneration = displayGeneration();
        bool layoutChanged = false;
        int resumeGeneration = power?.ResumeGeneration ?? 0;
        WaitHandle[]? powerWait = power is null ? null : [stop.WaitHandle, power.Awake];
        while (!stop.IsCancellationRequested)
        {
            if (powerWait is not null && WaitHandle.WaitAny(powerWait) == 0)
                return null;
            if (desktopAvailable != null && !desktopAvailable())
            {
                if (stop.WaitHandle.WaitOne(RetryDelay)) return null;
                if (firstFailure.HasValue) firstFailure = clock.GetTimestamp();
                continue;
            }
            int currentResume = power?.ResumeGeneration ?? 0;
            if (currentResume != resumeGeneration)
            {
                resumeGeneration = currentResume;
                // Time spent asleep cannot exhaust the retry budget.
                firstFailure = null;
            }
            if (firstFailure is long failedAt && clock.GetElapsedTime(failedAt) >= RecoveryWindow)
                return new($"Projection could not recover after a display change. {lastFailure}",
                    hasPresented || layoutChanged || displayGeneration() != startingGeneration);

            int generation = displayGeneration();
            bool DisplayChanged() => generation != displayGeneration();
            long? firstPresent = null;
            try
            {
                render(DisplayChanged, () =>
                {
                    hasPresented = true;
                    if (firstPresent is null && lastFailure is not null)
                        Console.WriteLine("Projection presented after reconnecting.");
                    firstPresent ??= clock.GetTimestamp();
                });
                return null;
            }
            catch (Exception failure)
            {
                if (stop.IsCancellationRequested) return null;
                if (!ProjectionRenderer.CanRecover(failure, hasPresented || firstFailure.HasValue || DisplayChanged()))
                    return new(failure.ToString());

                // A single successful present followed by another device loss is the same outage.
                long now = clock.GetTimestamp();
                if (firstPresent is long ready && clock.GetElapsedTime(ready, now) >= RecoveryWindow)
                    firstFailure = null;
                firstFailure ??= now;
                layoutChanged |= failure is DisplayUnavailableException { LayoutChanged: true };
                lastFailure = failure;
                var remaining = RecoveryWindow - clock.GetElapsedTime(firstFailure.Value, now);
                Console.Error.WriteLine($"Reconnecting projection: {failure.Message} (0x{failure.HResult:X8})");
                if (remaining > TimeSpan.Zero &&
                    stop.WaitHandle.WaitOne(remaining < RetryDelay ? remaining : RetryDelay)) return null;
            }
        }
        return null;
    }
}
