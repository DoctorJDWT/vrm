namespace Vrm;

internal sealed class CenterFramePacing
{
    private static readonly int[] SideRates = [0, 60, 30, 15];
    private int tier, previousTier = -1, cooldown, samples, idleSamples;
    private double total, reference;
    public int Goal { get; private set; }
    public int SideRate => SideRates[tier];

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
        tier = cooldown = samples = idleSamples = 0;
        previousTier = -1;
        total = 0;
    }

    public void Sample(double centerFps, double arrivals, double sideFps)
    {
        if (Goal == 0) return;
        // A mostly static Center must not slow an active side app.
        if (arrivals < Goal * .8)
        {
            if (++idleSamples >= 2)
            {
                tier = cooldown = 0;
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
        else if (measured >= Goal - 1 && tier > 0)
            next--;
        if (next == tier) return;
        reference = measured;
        previousTier = tier;
        tier = next;
    }
}
