using Vrm;

static void Expect(int actual, int expected, string scenario)
{
    if (actual != expected)
        throw new InvalidOperationException($"{scenario}: expected {expected} FPS, got {actual}");
}

var pacing = new CenterFramePacing();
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
