using System.Diagnostics;
using System.Globalization;
using Vrm;

internal static class CameraReplay
{
    // The Python camera benchmark emits only samples published by the live hand worker.
    private sealed record Sample(string Clip, int Frame, int Fps, HandPose Pose, double X, double Y, int Side)
    {
        public static Sample Parse(string line)
        {
            var fields = line.Split(',');
            return new(fields[0], int.Parse(fields[1]), int.Parse(fields[2]), (HandPose)int.Parse(fields[3]),
                double.Parse(fields[4], CultureInfo.InvariantCulture), double.Parse(fields[5], CultureInfo.InvariantCulture),
                int.Parse(fields[6]));
        }
    }

    private static int Pixel(double coordinate, int span) =>
        (int)Math.Round(Math.Clamp(coordinate, 0, 1) * 32767) * (span - 1) / 32767;

    public static void Run(string path, ProjectedWindows zones, Size size, List<(int Zone, nint App)> moves)
    {
        foreach (var clip in File.ReadLines(path).Select(Sample.Parse).GroupBy(sample => sample.Clip))
        foreach (bool centerPoints in new[] { false, true })
        {
            bool scripted = clip.Key == "scripted-manipulation";
            if (scripted && centerPoints) continue;
            var gestures = zones.Gestures;
            gestures.Reset();
            zones.ResizeGesture(1, 1f);
            int movesBefore = moves.Count, previousSide = 0;
            List<(int Frame, float Scale)> changes = [];
            List<int> dropFrames = [];
            List<int> engagements = [];
            foreach (var sample in clip)
            {
                var pose = sample.Pose;
                var point = new Point(Pixel(sample.X, size.Width), Pixel(sample.Y, size.Height));
                if (pose == HandPose.Point)
                {
                    if (centerPoints)
                        point = new Point(size.Width / 2, size.Height / 2);
                    else if (sample.X is < -.08 or > 1.08 || sample.Y is < -.08 or > 1.08)
                        pose = HandPose.Neutral;
                }
                long now = Stopwatch.Frequency + (long)sample.Frame * Stopwatch.Frequency / sample.Fps;
                if (pose != HandPose.Lost && previousSide != 0 && sample.Side != previousSide)
                    gestures.Update(HandPose.Lost, Point.Empty, size, zones, now);
                previousSide = pose == HandPose.Lost ? 0 : sample.Side;
                bool selected = gestures.VisiblePointer?.Engaged == true;
                var scale = zones.GestureScales;
                gestures.Update(pose, point, size, zones, now);
                if (!selected && gestures.VisiblePointer?.Engaged == true) engagements.Add(sample.Frame);
                if (scale != zones.GestureScales) changes.Add((sample.Frame, zones.GestureScales?[1] ?? 1f));
                if (scripted)
                {
                    int previousMoves = moves.Count;
                    Application.DoEvents();
                    if (moves.Count > previousMoves) dropFrames.Add(sample.Frame);
                }
            }
            Application.DoEvents();
            var requests = moves.Skip(movesBefore).ToArray();
            string target = scripted ? "fixture calibration" : centerPoints ? "every point on app" : "default mapping";
            Console.WriteLine($"{clip.Key}, {target}: engaged frames [{string.Join(", ", engagements)}], " +
                $"resize (frame, scale) [{string.Join(", ", changes)}], move destinations [{string.Join(", ", requests.Select(move => move.Zone))}]");
            if (scripted)
            {
                Console.WriteLine($"Scripted drop frames [{string.Join(", ", dropFrames)}]");
                if (engagements is not [>= 8 and < 23] ||
                    changes is not [(>= 23 and < 47, .5f), (>= 47 and < 70, 1f)] ||
                    dropFrames is not [>= 125 and < 133] || !requests.SequenceEqual([(2, zones.Source(1))]))
                    throw new InvalidOperationException("Scripted images must select the app, shrink it, expand it and drop it once in the right zone");
                continue;
            }
            if (requests.Length != 0 || changes.Count != 0 || (clip.Key.StartsWith("head-") && engagements.Count != 0))
                throw new InvalidOperationException($"Unexpected desktop activation in {clip.Key}");
            if (clip.Key.StartsWith("asl_") && centerPoints &&
                (engagements.Count != 1 || engagements[0] is < 135 or > 161))
                throw new InvalidOperationException("Expected one engagement during the sustained real index point");
        }
    }
}
