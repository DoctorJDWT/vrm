namespace Vrm;

// Upper bucket edges are within 1% above the measured value (floor 1 microsecond).
internal sealed class TimingHistogram
{
    private static readonly double LogStep = Math.Log(1.01);
    private readonly long[] buckets = new long[4096];
    public long Count { get; private set; }
    public double Maximum { get; private set; }
    public double WorstTime { get; private set; }

    public void Add(double milliseconds, double elapsedSeconds = 0)
    {
        int bucket = milliseconds <= .001 ? 0 : (int)Math.Ceiling(Math.Log(milliseconds * 1000) / LogStep);
        buckets[Math.Min(bucket, buckets.Length - 1)]++;
        Count++;
        if (milliseconds > Maximum)
        {
            Maximum = milliseconds;
            WorstTime = elapsedSeconds;
        }
    }

    public double Percentile(double fraction)
    {
        long remaining = (long)Math.Ceiling(Count * fraction);
        for (int i = 0; i < buckets.Length; i++)
        {
            remaining -= buckets[i];
            if (remaining <= 0) return Math.Min(Maximum, .001 * Math.Exp(i * LogStep));
        }
        return Maximum;
    }
}
