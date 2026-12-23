using Vrm;

static void Expect(int actual, int expected, string scenario)
{
    if (actual != expected)
        throw new InvalidOperationException($"{scenario}: expected {expected} FPS, got {actual}");
}

var pacing = new CenterFramePacing();
Expect(CommitPressure.SideLimit(.927, 8.8, 0), 15, "Critical commit");
Expect(CommitPressure.SideLimit(.81, 30, 0), 30, "Warning commit");
Expect(CommitPressure.SideLimit(.77, 29, 15), 30, "Pressure hysteresis");
Expect(CommitPressure.SideLimit(.68, 37, 30), 0, "Recovered commit");
Expect(CommitPressure.SideLimit(.50, 8, 0), 0, "Small system with half its commit free");
for (int priority = 0; priority < 6; priority++)
{
    var first = new HashSet<int>();
    for (int rotation = 0; rotation < 5; rotation++)
    {
        var order = Enumerable.Range(0, 6).Select(slot => CenterFramePacing.ServiceIndex(slot, priority, rotation, 6)).ToArray();
        Expect(order[0], priority, "Focused pane first");
        Expect(order.Distinct().Count(), 6, "Every pane exactly once");
        first.Add(order[1]);
    }
    Expect(first.Count, 5, "Fair rotation");
}
Expect((int)CenterFramePacing.SelectionPeriod(60, 120, TimeSpan.FromSeconds(1d / 60), 12000), 0,
    "Native 60 Hz capture does not wait for a second clock");
Expect((int)CenterFramePacing.SelectionPeriod(30, 120, TimeSpan.FromSeconds(1d / 60), 12000), 400,
    "Contended sides still obey the adaptive budget");
Expect((int)CenterFramePacing.SelectionPeriod(60, 120, TimeSpan.Zero, 12000), 200,
    "Unpaced captures still use the selection clock");
pacing.SetGoal(60); // A 60 Hz side has focus.
for (int i = 0; i < 3; i++)
    pacing.Sample(55, 60, 80);
Expect(pacing.SideRate, 60, "Side focus triggers an adaptive trial");

int Limit(int pane, int focus, int native, int output = 165, int request = 165, bool stagger = false) =>
    CenterFramePacing.PaneFpsLimit(pane, focus, native, output, request, pacing.SideRate, stagger);

Expect(Limit(0, 1, 165), 165, "165 Hz Center while Left is focused");
Expect(Limit(1, 1, 60), 60, "Focused Left at native rate");
Expect(Limit(2, 1, 144), 60, "Nonfocused high-refresh side still yields");
Expect(Limit(0, 2, 165), 165, "Center after focus moves between sides");
Expect(Limit(2, 2, 144), 144, "Newly focused high-refresh side");
Expect(Limit(0, 1, 165, request: 120), 120, "Lower Center goal with same side focused");
Expect(Limit(0, 1, 165, request: 30), 60, "Center goal below current adaptive rate");
Expect(Limit(0, 1, 60, output: 60), 60, "Output-limited Center");
Expect(Limit(0, 1, 120), 120, "Source-limited Center");
Expect(Limit(0, 1, 165, stagger: true), 60, "Explicit staggering experiment");

for (int i = 0; i < 6; i++)
    pacing.Sample(57, 60, 80); // Keep the first tier, then allow its cooldown.
for (int i = 0; i < 3; i++)
    pacing.Sample(55, 60, 80);
Expect(pacing.SideRate, 30, "Further contention tightens the adaptive tier");
Expect(Limit(0, 1, 165), 165, "Center with a 30 FPS adaptive rate");
Expect(Limit(1, 1, 60), 60, "Focused side with a 30 FPS adaptive rate");
Expect(Limit(2, 1, 60), 30, "Other side with a 30 FPS adaptive rate");

pacing.SetGoal(0);  // The renderer clears the old trial on a focus change.
Expect(pacing.SideRate, 0, "Reset after leaving side focus");
Expect(Limit(1, 0, 60, request: 0), 165, "Disabled goal uses output cadence");
pacing.SetGoal(165);
for (int i = 0; i < 3; i++)
    pacing.Sample(145, 165, 100);
Expect(pacing.SideRate, 60, "Center focus can still tighten side rate");
Expect(Limit(0, 0, 165), 165, "Focused Center");
Expect(Limit(1, 0, 144), 60, "High-refresh side while Center has focus");

var nativeSides = new CenterFramePacing();
nativeSides.SetGoal(165);
for (int i = 0; i < 3; i++)
    nativeSides.Sample(145, 165, 60);
Expect(nativeSides.SideRate, 30, "60 Hz side workload trials the first effective cap");
for (int i = 0; i < 3; i++)
    nativeSides.Sample(145, 165, 30);
Expect(nativeSides.SideRate, 0, "An ineffective trial restores the original uncapped rate");

var quietSides = new CenterFramePacing();
quietSides.SetGoal(165);
for (int i = 0; i < 3; i++)
    quietSides.Sample(145, 165, 15);
Expect(quietSides.SideRate, 0, "No trial when even the lowest cap cannot reduce traffic");

var starvedCapture = new CenterFramePacing();
starvedCapture.SetGoal(120);
for (int i = 0; i < 3; i++)
    starvedCapture.Sample(75, 76, 60);
Expect(starvedCapture.SideRate, 30, "Starved 120 Hz capture still trials a side cap");
for (int i = 0; i < 3; i++)
    starvedCapture.Sample(80, 81, 30);
Expect(starvedCapture.SideRate, 30, "Improved but starved capture retains its cap");
starvedCapture.Sample(11, 12, 30);
starvedCapture.Sample(11, 12, 30);
Expect(starvedCapture.SideRate, 30, "Severe capture starvation is not mistaken for idle");
for (int sample = 0; sample < 24; sample++)
{
    starvedCapture.Sample(75, 80, 30);
    Expect(starvedCapture.SideRate, 30, "Sustained contention must not force sides below 30");
}

static int TrialForSixPanes(int priority, int requested, int[] selected)
{
    int[] native = [165, 60, 60, 60, 60, 60];
    var controller = new CenterFramePacing();
    controller.SetGoal(priority == 0 ? requested : native[priority]);
    double busiest = selected.Select((fps, pane) =>
        CenterFramePacing.ThrottleableRate(pane, priority, fps, native[pane], requested)).Max();
    for (int sample = 0; sample < 3; sample++)
        controller.Sample(selected[priority], native[priority], busiest);
    return controller.SideRate;
}

Expect(TrialForSixPanes(1, 165, [155, 55, 60, 60, 60, 60]), 30,
    "Protected Center cannot make a no-op 60 FPS trial look effective");
Expect(TrialForSixPanes(0, 165, [145, 60, 0, 0, 0, 0]), 30,
    "Four idle sides cannot hide the one active side");
Expect(TrialForSixPanes(1, 165, [155, 55, 0, 0, 0, 0]), 0,
    "All nonpriority work is idle or protected");
Expect(TrialForSixPanes(1, 120, [155, 55, 0, 0, 0, 0]), 60,
    "A lower configured Center budget permits an effective trial");
Console.WriteLine("Center and side focus pacing checks passed.");

static void SampleWindow(CenterFramePacing controller, double fps, double arrivals, double sides)
{
    for (int i = 0; i < 3; i++) controller.Sample(fps, arrivals, sides);
}

var recovery = new CenterFramePacing();
var steadyGame = new CenterFramePacing();
steadyGame.SetGoal(120);
SampleWindow(steadyGame, 90, 92, 60);
SampleWindow(steadyGame, 95, 96, 30);
for (int window = 0; window < 11; window++) SampleWindow(steadyGame, 95, 96, 30);
Expect(steadyGame.SideRate, 60, "A steady sub-goal game cannot lock sides at 30 indefinitely");
SampleWindow(steadyGame, 90, 92, 60);
Expect(steadyGame.SideRate, 30, "A harmful probe restores the lower side budget");
recovery.SetGoal(165);
SampleWindow(recovery, 145, 165, 60);
Expect(recovery.SideRate, 30, "Trial skips ineffective 60 FPS tier");
SampleWindow(recovery, 165, 165, 30);
Expect(recovery.SideRate, 30, "Successful tightening is retained");
SampleWindow(recovery, 165, 165, 30);
Expect(recovery.SideRate, 30, "Successful trial has one cooldown window");
SampleWindow(recovery, 165, 165, 30);
Expect(recovery.SideRate, 60, "Recovered priority trials a less restrictive tier");
SampleWindow(recovery, 145, 165, 60);
Expect(recovery.SideRate, 30, "Harmful relaxation restores the prior tier");
for (int i = 0; i < 4; i++)
{
    SampleWindow(recovery, 165, 165, 30);
    Expect(recovery.SideRate, 30, "Failed trial has four cooldown windows");
}
recovery.Sample(0, 0, 60);
Expect(recovery.SideRate, 30, "One idle sample does not release the cap");
recovery.Sample(0, 0, 60);
Expect(recovery.SideRate, 0, "Two idle samples release the cap");
recovery.Sample(145, 165, 60);
recovery.Sample(145, 165, 60);
Expect(recovery.SideRate, 0, "Idle reset discards the partial averaging window");
recovery.Sample(145, 165, 60);
Expect(recovery.SideRate, 30, "Active workload can trial again after idle reset");
recovery.SetGoal(120);
Expect(recovery.SideRate, 0, "New goal clears an outstanding trial");
SampleWindow(recovery, 120, 120, 60);
Expect(recovery.SideRate, 0, "Old trial does not leak into a new goal");
recovery.SetGoal(0);
SampleWindow(recovery, 0, 165, 165);
Expect(recovery.SideRate, 0, "Disabled pacing does not start trials");
Console.WriteLine("Pacing rollback, cooldown, idle and goal-reset checks passed.");

static void Check(bool condition, string scenario)
{
    if (!condition) throw new InvalidOperationException(scenario);
}

var histogram = new TimingHistogram();
Check(histogram.Percentile(.5) == 0, "Empty histogram returns zero");
foreach (double invalid in new[] { double.NaN, double.PositiveInfinity, double.NegativeInfinity, -1d })
    histogram.Add(invalid);
Check(histogram.Count == 0 && histogram.Maximum == 0, "Invalid durations are ignored");
foreach (double invalid in new[] { double.NaN, double.PositiveInfinity, -.01, 1.01 })
{
    bool rejected = false;
    try { histogram.Percentile(invalid); }
    catch (ArgumentOutOfRangeException) { rejected = true; }
    Check(rejected, "Invalid percentile must be rejected");
}

double[] durations = [0, .0001, .001, .00101, .01, .1, 1, 8.33, 16.67, 100, 1000];
foreach (double duration in durations) histogram.Add(duration, duration + 1);
Check(histogram.Count == durations.Length, "All finite nonnegative samples are counted");
Check(histogram.Maximum == 1000 && histogram.WorstTime == 1001, "Maximum retains its sample time");
for (int i = 0; i < durations.Length; i++)
{
    double estimate = histogram.Percentile((i + .5) / durations.Length);
    Check(estimate >= durations[i] * (1 - 1e-12) &&
        estimate <= Math.Max(.001, durations[i] * 1.01) * (1 + 1e-12),
        "Percentile is an upper bound within one percent or the microsecond floor");
}
Check(histogram.Percentile(1) == histogram.Maximum, "100th percentile returns maximum");
var nonzero = new TimingHistogram();
nonzero.Add(100);
Check(nonzero.Percentile(0) == 100, "Zero percentile selects the first occupied bucket");
nonzero.Add(double.MaxValue, 42);
Check(nonzero.Percentile(1) == double.MaxValue && nonzero.WorstTime == 42,
    "Saturated bucket preserves extreme finite values without overflow");
Console.WriteLine("Timing histogram deterministic checks passed.");
