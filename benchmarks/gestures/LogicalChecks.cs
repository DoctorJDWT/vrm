using System.Diagnostics;
using Vrm;

// No native windows, screen enumeration, input injection, camera or GPU access.
internal static class LogicalChecks
{
    public static void Run()
    {
        var size = new Size(300, 100);
        Check(NativeShell.Map(new Point(-50, 25), new Rectangle(-100, 0, 100, 50),
            new Rectangle(7000, 4200, 600, 120)) == new Point(7300, 4260), "Tray mapping across DPI and negative coordinates");
        Check(SplitPointer.ForwardWakeKey(Keys.PrintScreen) && SplitPointer.ForwardWakeKey(Keys.LWin), "Native capture wake keys");
        Check(SnippingControls.IsToolbar("XamlWindow", new Rectangle(0, 0, 620, 80)) &&
            !SnippingControls.IsToolbar("XamlWindow", new Rectangle(0, 0, 3840, 2160)), "Distinguish toolbar from dimmer");
        Check(SnippingControls.KeepSession(false, true, 5000) && SnippingControls.KeepSession(false, false, 1499) &&
            !SnippingControls.KeepSession(false, false, 1500), "Capture transition and release");
        var pose = new float[2 * PaneScaler.PoseValuesPerPane];
        PointerChecks.SetPane(pose, 0, -1, 1, 1, 1);
        PointerChecks.SetPane(pose, 1, -1, 1, 1, 1);
        Check(WallpaperCoverage.Interior(pose, size) == new Rectangle(4, 4, 292, 92), "Wallpaper inset");
        var mailbox = new PoseMailbox();
        var sample = (float[])pose.Clone();
        mailbox.Publish(ref sample, default);
        var firstPose = mailbox.Read()!;
        sample[0] = 23;
        mailbox.Publish(ref sample, default);
        sample[0] = 42;
        mailbox.Publish(ref sample, default);
        Check(mailbox.Read()!.Panes[0] == 42 && firstPose.Panes[0] == -1, "Unread poses coalesce without changing displayed geometry");
        var zones = new ProjectedWindows(2, new Rectangle(Point.Empty, size), false);
        zones.Present(pose, pose);
        var point = new Point(150, 50);
        Check(zones.Hit(point, size).Zone == 0, "Valid overlapping panes retain draw order");
        Check(zones.Hit(point, Size.Empty).Zone == -1, "Empty output cannot be hit");

        // A malformed foreground pane must not hide a valid pane behind it.
        foreach (float invalid in new[] { float.NaN, float.PositiveInfinity, 0f })
        {
            for (int vertex = 0; vertex < 4; vertex++) pose[vertex * 5 + 3] = invalid;
            Check(zones.Hit(point, size).Zone == 1, $"Invalid depth {invalid} intercepted a hit");
        }
        PointerChecks.SetPane(pose, 0, -1, 1, 1, 1);
        pose[4] = float.NaN;
        Check(zones.Hit(point, size).Zone == 1, "Non-finite texture coordinates intercepted a hit");
        PointerChecks.SetPane(pose, 0, -1, 1, 1, 1);

        var gestures = zones.Gestures;
        long now = Stopwatch.Frequency;
        Check(gestures.Update(HandPose.Point, point, size, zones, now), "First point must publish");
        var first = gestures.VisiblePointer;
        // Warm the path before checking allocations; time measurement belongs to the timing harness.
        for (int i = 0; i < 100; i++)
            gestures.Update(HandPose.Point, point, size, zones, ++now);
        long allocated = GC.GetAllocatedBytesForCurrentThread();
        for (int i = 0; i < 1000; i++)
            Check(!gestures.Update(HandPose.Point, point, size, zones, ++now), "Stationary point requested redraw");
        allocated = GC.GetAllocatedBytesForCurrentThread() - allocated;
        Check(ReferenceEquals(first, gestures.VisiblePointer), "Stationary point replaced the published pointer");
        Check(allocated == 0, $"Stationary point allocated {allocated} bytes");
        Check(gestures.Update(HandPose.Point, new Point(200, 50), size, zones, ++now), "Moving point failed to publish");
        Check(gestures.Update(HandPose.Pinch, point, Size.Empty, zones, ++now), "Empty output failed to cancel pointer");
        Check(gestures.VisiblePointer == null, "Empty output retained pointer");
        Console.WriteLine("Logical hit validity, pointer publication, zero-allocation stationary samples and empty-output cancellation passed.");
    }

    private static void Check(bool valid, string scenario)
    {
        if (!valid) throw new InvalidOperationException(scenario);
    }
}
