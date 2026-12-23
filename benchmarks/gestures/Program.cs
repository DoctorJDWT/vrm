using System.Diagnostics;
using Vrm;

internal static class Program
{
    [STAThread]
    private static void Main(string[] args)
    {
        if (args is ["--logical"])
        {
            LogicalChecks.Run();
            return;
        }
        Application.SetHighDpiMode(HighDpiMode.PerMonitorV2);
        if (args is ["--pointer-only"])
        {
            PointerChecks.Run();
            return;
        }
        if (args is ["--placement-only"])
        {
            PlacementChecks.Run();
            return;
        }
        if (args.Length == 0)
        {
            PlacementChecks.Run();
            PointerChecks.Run();
        }
        using var host = new MessageWindow();
        using var app = new MessageWindow();
        Environment.SetEnvironmentVariable("VRM_ZONE_HOST", host.Handle.ToString());
        var size = new Size(300, 100);
        var zones = new ProjectedWindows(3, new Rectangle(Point.Empty, size), false);
        var pose = new float[3 * PaneScaler.PoseValuesPerPane];
        for (int zone = 0; zone < 3; zone++)
        {
            for (int vertex = 0; vertex < 4; vertex++)
            {
                int start = zone * PaneScaler.PoseValuesPerPane + vertex * 5;
                pose[start] = -1 + 2f * (zone + vertex / 2) / 3;
                pose[start + 1] = vertex % 2 == 0 ? -1f : 1f;
                pose[start + 3] = 1;
                pose[start + 4] = vertex / 2;
            }
        }
        zones.Present(pose, pose);
        zones.Assign(1, app.Handle);
        if (args is ["--replay", var path])
        {
            CameraReplay.Run(path, zones, size, host.Moves);
            return;
        }
        if (args.Length != 0)
            throw new ArgumentException("Expected --replay <camera trace>");
        var gestures = zones.Gestures;
        long now = Stopwatch.Frequency;
        void Sample(HandPose hand, int x, int elapsed = 40)
        {
            now += elapsed * Stopwatch.Frequency / 1000;
            gestures.Update(hand, new Point(x, 50), size, zones, now);
        }
        void Hold(HandPose hand, int frames, int x = 150)
        {
            for (int i = 0; i < frames; i++) Sample(hand, x);
        }
        void Check(bool valid, string scenario)
        {
            if (!valid) throw new InvalidOperationException(scenario);
        }
        void DragAndRelease()
        {
            Hold(HandPose.Pinch, 4);
            Hold(HandPose.Pinch, 5, 250);
            Hold(HandPose.Point, 4, 150);
            Application.DoEvents();
        }

        Sample(HandPose.Point, 150);
        DragAndRelease();
        Check(host.Moves.Count == 0, "A passing point followed by a pinch moved an unselected app");
        Hold(HandPose.Point, 10);
        Check(gestures.VisiblePointer is { Engaged: true }, "Dwelling on an app failed to select it");
        Hold(HandPose.Closed, 4);
        Check(zones.GestureScales == null, "A short fist resized the selection");
        Hold(HandPose.Closed, 9);
        Check(zones.GestureScales?[1] == .5f, "A sustained fist failed to shrink the selection");
        Hold(HandPose.Open, 12);
        Check(zones.GestureScales == null, "A sustained open palm failed to restore the selection");
        Hold(HandPose.Closed, 7);
        Hold(HandPose.Neutral, 2);
        Hold(HandPose.Closed, 7);
        Check(zones.GestureScales == null, "Multiple neutral frames joined two short fists");
        Hold(HandPose.Point, 10);
        Hold(HandPose.Closed, 7);
        Sample(HandPose.Neutral, 150);
        Sample(HandPose.Closed, 150, 180);
        Hold(HandPose.Closed, 6);
        Check(zones.GestureScales == null, "Late reacquisition joined two short fists");
        Hold(HandPose.Point, 10);
        Hold(HandPose.Closed, 7);
        Sample(HandPose.Neutral, 150);
        Hold(HandPose.Closed, 5);
        Check(zones.GestureScales == null, "Neutral time was counted as resize dwell");
        Hold(HandPose.Closed, 2);
        Check(zones.GestureScales?[1] == .5f, "One uncertain frame prevented a held fist from shrinking the app");
        Hold(HandPose.Open, 12);
        DragAndRelease();
        Check(host.Moves.SequenceEqual([(2, app.Handle)]), "Drop must send exactly one move to the last held zone");

        Hold(HandPose.Point, 10);
        Hold(HandPose.Neutral, 4);
        Sample(HandPose.Point, 150);
        Check(gestures.VisiblePointer is { Engaged: true }, "A transient intermediate pose canceled selection");
        Hold(HandPose.Neutral, 7);
        Check(gestures.VisiblePointer == null, "Sustained neutral failed to hide the pointer");
        Sample(HandPose.Point, 150);
        Check(gestures.VisiblePointer is { Engaged: false }, "A passing point re-engaged a canceled selection");
        Hold(HandPose.Closed, 12);
        Check(zones.GestureScales == null, "A fist resized an app without a fresh dwell");
        DragAndRelease();
        Check(host.Moves.Count == 1, "A pinch moved an app without a fresh dwell");

        foreach (HandPose interruption in new[] { HandPose.Lost, HandPose.Neutral })
        {
            Hold(HandPose.Point, 10);
            Hold(HandPose.Pinch, 4);
            Hold(HandPose.Pinch, 5, 250);
            Hold(interruption, 7);
            Hold(HandPose.Point, 4);
            Application.DoEvents();
            Check(host.Moves.Count == 1, $"{interruption} during drag still triggered a drop");
        }
        Hold(HandPose.Point, 10);
        Sample(HandPose.Closed, 150, 350);
        Hold(HandPose.Closed, 12);
        Check(zones.GestureScales == null, "A stale selection survived a gap in tracking");
        Hold(HandPose.Point, 10);
        zones.Assign(1, host.Handle);
        Sample(HandPose.Point, 150);
        Check(gestures.VisiblePointer is { Engaged: false }, "A replacement app inherited the previous dwell");
        DragAndRelease();
        Check(host.Moves.Count == 1, "A replacement app inherited the previous selection");
        Console.WriteLine("Gesture selection, resize, drag, release, and cancellation checks passed.");
    }

    private sealed class MessageWindow : NativeWindow, IDisposable
    {
        public List<(int Zone, nint App)> Moves { get; } = [];
        public MessageWindow() => CreateHandle(new CreateParams { Parent = -3 }); // HWND_MESSAGE
        protected override void WndProc(ref Message message)
        {
            if (message.Msg == ProjectedWindows.Move)
                Moves.Add(((int)message.WParam, message.LParam));
            else
                base.WndProc(ref message);
        }
        public void Dispose() => DestroyHandle();
    }
}
