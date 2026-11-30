using System.Numerics;

namespace Vrm;

internal sealed class PointerProjection
{
    private readonly Pane[] panes;
    public float[] Pose { get; }

    public PointerProjection(float[] pose, int count)
    {
        Pose = pose;
        panes = new Pane[count];
        for (int i = 0; i < count; i++)
            panes[i] = new Pane(pose, i);
    }

    public Point? FindCrossing(int index, Point previous, Point proposed,
        IReadOnlyList<PaneLayout> layouts, bool[] manual)
    {
        var source = layouts[index].Source;
        // Pixel centers lie half a pixel inside the geometric desktop edges.
        var start = new Vector2(previous.X - source.Left + .5f, previous.Y - source.Top + .5f);
        var delta = new Vector2(proposed.X - previous.X, proposed.Y - previous.Y);
        float tx = ExitTime(start.X, delta.X, source.Width);
        float ty = ExitTime(start.Y, delta.Y, source.Height);
        bool vertical = ty <= tx;
        bool forward = (vertical ? delta.Y : delta.X) > 0;
        int direction = forward ? 1 : -1;
        var exit = start + delta * Math.Min(tx, ty);
        float fraction = vertical ? exit.X / source.Width : exit.Y / source.Height;
        var from = panes[index];
        var seam = Project(AtFraction(from.Edge(vertical, forward), Math.Clamp(fraction, 0, 1)));
        float cross = Cross(seam, vertical);
        float along = Along(seam, vertical);

        Point? crossing = null;
        float closest = float.PositiveInfinity;
        for (int i = 0; i < panes.Length; i++)
        {
            if (i == index || manual[i]) continue;
            var target = panes[i];
            if ((Along(target.Center, vertical) - Along(from.Center, vertical)) * direction <= 0)
                continue;
            if (!ExtendsPast(target.Edge(vertical, forward), vertical, along, direction))
                continue;
            var edge = target.Edge(vertical, !forward);
            for (int j = 1; j < edge.Length; j++)
            {
                var first = edge[j - 1];
                var last = edge[j];
                var a = Project(first.Position);
                var b = Project(last.Position);
                float span = Cross(b, vertical) - Cross(a, vertical);
                if (Math.Abs(span) < 1e-6f) continue;
                float screenFraction = (cross - Cross(a, vertical)) / span;
                if (screenFraction is not (>= 0 and <= 1)) continue;
                float distance = Math.Abs(along - Along(Vector2.Lerp(a, b, screenFraction), vertical));
                if (distance >= closest) continue;

                // Undo perspective division to recover the desktop coordinate.
                float t = screenFraction * first.Position.Z /
                    ((1 - screenFraction) * last.Position.Z + screenFraction * first.Position.Z);
                float desktopFraction = first.Fraction + (last.Fraction - first.Fraction) * t;
                var destination = layouts[i].Source;
                int length = vertical ? destination.Width : destination.Height;
                int pixel = Math.Clamp((int)(desktopFraction * length), 0, length - 1);
                crossing = vertical
                    ? new Point(destination.Left + pixel, forward ? destination.Top : destination.Bottom - 1)
                    : new Point(forward ? destination.Left : destination.Right - 1, destination.Top + pixel);
                closest = distance;
            }
        }
        return crossing;
    }

    private static float ExitTime(float start, float delta, int length) => delta switch
    {
        > 0 => (length - start) / delta,
        < 0 => -start / delta,
        _ => float.PositiveInfinity
    };

    private static Vector2 Project(Vector3 v) => new(v.X / v.Z, v.Y / v.Z);
    private static float Cross(Vector2 v, bool vertical) => vertical ? v.X : v.Y;
    private static float Along(Vector2 v, bool vertical) => vertical ? v.Y : v.X;

    private static Vector3 AtFraction(EdgePoint[] edge, float fraction)
    {
        for (int j = 1; j < edge.Length; j++)
        {
            var first = edge[j - 1];
            var last = edge[j];
            if (fraction <= last.Fraction)
                return Vector3.Lerp(first.Position, last.Position,
                    (fraction - first.Fraction) / (last.Fraction - first.Fraction));
        }
        return edge[^1].Position;
    }

    private static bool ExtendsPast(EdgePoint[] edge, bool vertical, float along, int direction)
    {
        foreach (var point in edge)
            if ((Along(Project(point.Position), vertical) - along) * direction >= 0)
                return true;
        return false;
    }

    private readonly record struct EdgePoint(Vector3 Position, float Fraction);

    private sealed class Pane
    {
        private readonly EdgePoint[] top, bottom, left, right;
        public Vector2 Center { get; }

        public Pane(float[] pose, int pane)
        {
            int start = pane * PaneScaler.PoseValuesPerPane;
            const int stride = PaneScaler.TrackedVertexValues;
            int columns = PaneScaler.IsCurved(pose, pane) ? PaneScaler.MaxTrackedVertices / 2 : 2;
            // Match the shader's letterboxing and bottom/top vertex pairs.
            float fit = pose[start + 2];
            if (fit <= 0) fit = 1;
            float insetX = (1 - Math.Min(1, fit)) / 2;
            float insetY = (1 - Math.Min(1, 1 / fit)) / 2;
            Vector3 Vertex(int offset) => new(pose[offset], -pose[offset + 1], pose[offset + 3]);
            var topColumns = new EdgePoint[columns];
            var bottomColumns = new EdgePoint[columns];
            for (int i = 0; i < columns; i++)
            {
                int offset = start + i * 2 * stride;
                var low = Vertex(offset);
                var high = Vertex(offset + stride);
                float u = pose[offset + 4];
                topColumns[i] = new(Vector3.Lerp(high, low, insetY), u);
                bottomColumns[i] = new(Vector3.Lerp(low, high, insetY), u);
            }
            top = ClipEdge(topColumns, insetX);
            bottom = ClipEdge(bottomColumns, insetX);
            left = [new(top[0].Position, 0), new(bottom[0].Position, 1)];
            right = [new(top[^1].Position, 0), new(bottom[^1].Position, 1)];
            Center = Project((AtFraction(top, .5f) + AtFraction(bottom, .5f)) / 2);
        }

        private static EdgePoint[] ClipEdge(EdgePoint[] points, float inset)
        {
            if (inset == 0) return points;
            var edge = new List<EdgePoint>(points.Length) { new(AtFraction(points, inset), 0) };
            foreach (var point in points)
                if (point.Fraction > inset && point.Fraction < 1 - inset)
                    edge.Add(new(point.Position, (point.Fraction - inset) / (1 - 2 * inset)));
            edge.Add(new(AtFraction(points, 1 - inset), 1));
            return edge.ToArray();
        }

        public EdgePoint[] Edge(bool vertical, bool forward) =>
            (vertical, forward) switch
            {
                (true, true) => bottom,
                (true, false) => top,
                (false, true) => right,
                (false, false) => left
            };
    }
}
