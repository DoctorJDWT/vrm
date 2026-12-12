namespace Vrm;

// Upper bucket edges are within 1% above the measured value (floor 1 microsecond).
// The saturated final bucket uses the observed maximum instead.
internal sealed class TimingHistogram
{
    private static readonly double LogStep = Math.Log(1.01);
    private static readonly double LogMinimum = Math.Log(.001);
    private readonly long[] buckets = new long[4096];
    private int firstBucket = 4095, lastBucket;
    public long Count { get; private set; }
    public double Maximum { get; private set; }
    public double WorstTime { get; private set; }

    public void Add(double milliseconds, double elapsedSeconds = 0)
    {
        // Invalid clock/query results must not corrupt the distribution or its maximum.
        if (!double.IsFinite(milliseconds) || milliseconds < 0) return;
        double index = milliseconds <= .001 ? 0 : Math.Ceiling((Math.Log(milliseconds) - LogMinimum) / LogStep);
        int bucket = (int)Math.Min(index, buckets.Length - 1);
        buckets[bucket]++;
        firstBucket = Math.Min(firstBucket, bucket);
        lastBucket = Math.Max(lastBucket, bucket);
        Count++;
        if (milliseconds > Maximum)
        {
            Maximum = milliseconds;
            WorstTime = elapsedSeconds;
        }
    }

    public double Percentile(double fraction)
    {
        if (!double.IsFinite(fraction) || fraction < 0 || fraction > 1)
            throw new ArgumentOutOfRangeException(nameof(fraction));
        if (Count == 0) return 0;
        long remaining = Math.Max(1, (long)Math.Ceiling(Count * fraction));
        for (int i = firstBucket; i <= lastBucket; i++)
        {
            remaining -= buckets[i];
            if (remaining <= 0)
                return i == buckets.Length - 1 ? Maximum : Math.Min(Maximum, .001 * Math.Exp(i * LogStep));
        }
        return Maximum;
    }
}
