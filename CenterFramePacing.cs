namespace Vrm;

internal sealed class CenterFramePacing
{
    private static readonly int[] SideRates = [0, 60, 30];
    private int tier, previousTier = -1, cooldown, samples, idleSamples, cappedWindows;
    private double total, reference;
    public int Goal { get; private set; }
    public int SideRate => SideRates[tier];

    public static int ServiceIndex(int slot, int priority, int rotation, int count)
    {
        if (slot == 0) return priority;
        int offset = (slot - 1 + rotation) % (count - 1);
        return offset < priority ? offset : offset + 1;
    }

    public static long SelectionPeriod(int cap, int outputFps, TimeSpan captureInterval, long frequency)
    {
        if (cap <= 0 || cap >= outputFps || captureInterval.TotalSeconds * cap >= .999)
            return 0;
        return frequency / cap;
    }

    public static double ThrottleableRate(int pane, int priority, double selectedFps, int availableFps, int centerGoal)
    {
        double rate = Math.Min(selectedFps, availableFps);
        if (pane == priority || (pane == 0 && rate <= centerGoal + 2))
            return 0;
        return rate;
    }

    public static int PaneFpsLimit(int pane, int priority, int availableFps, int outputFps,
        int requestedCenterFps, int adaptiveRate, bool staggerSides)
    {
        int ceiling = requestedCenterFps > 0 ? availableFps : outputFps;
        int otherPaneLimit = staggerSides ? 60 : adaptiveRate;
        if (pane == priority || otherPaneLimit == 0)
            return ceiling;
        // Follow-active can throttle other apps while Center keeps its configured capture budget.
        if (pane == 0 && !staggerSides)
            otherPaneLimit = Math.Max(otherPaneLimit, requestedCenterFps);
        return Math.Min(ceiling, otherPaneLimit);
    }

    public void SetGoal(int fps)
    {
        if (Goal == fps) return;
        Goal = fps;
        tier = cooldown = samples = idleSamples = cappedWindows = 0;
        previousTier = -1;
        total = 0;
    }

    public void Sample(double centerFps, double arrivals, double sideFps)
    {
        if (Goal == 0) return;
        // A mostly static Center must not slow an active side app.
        // Capture can be starved well below the target even while the app is moving.
        // Only a nearly static capture stream is evidence that the pane is idle.
        if (arrivals <= 2)
        {
            if (++idleSamples >= 2)
            {
                tier = cooldown = cappedWindows = 0;
                previousTier = -1;
            }
            samples = 0;
            total = 0;
            return;
        }
        idleSamples = 0;
        total += centerFps;
        if (++samples < 3) return;
        double measured = total / samples;
        samples = 0;
        total = 0;

        if (previousTier >= 0)
        {
            bool tightened = tier > previousTier;
            bool keep = tightened ? measured >= Goal - 1 || measured >= reference + 1.5
                                  : measured >= Math.Min(Goal - 1, reference - 1);
            if (!keep) tier = previousTier;
            previousTier = -1;
            cooldown = keep ? 1 : 4;
            return;
        }
        if (cooldown > 0)
        {
            cooldown--;
            return;
        }
        int next = tier;
        if (measured < Goal - 1)
        {
            // A native 60 Hz side cannot benefit Center by being capped at 60.
            // Trial the least restrictive tier that can reduce the measured workload.
            for (int candidate = tier + 1; candidate < SideRates.Length; candidate++)
            {
                if (sideFps <= SideRates[candidate] + 2) continue;
                next = candidate;
                break;
            }
        }
        if (next == tier && tier > 0 && (measured >= Goal - 1 || ++cappedWindows >= 10))
            next--;
        if (next == tier) return;
        cappedWindows = 0;
        reference = measured;
        previousTier = tier;
        tier = next;
    }
}
