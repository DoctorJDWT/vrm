using System.Numerics;
using Vrm;

internal static class PointerChecks
{
    public static void Run()
    {
        var screen = Screen.AllScreens[0];
        var bounds = new Rectangle(-1600, -400, 257, 129);
        if (SplitPointer.RecoveryTarget(bounds, bounds) != new Point(-1472, -336) ||
            SplitPointer.RecoveryTarget(bounds, new Rectangle(-1601, -401, 2, 2)) != bounds.Location ||
            SplitPointer.RecoveryTarget(bounds, new Rectangle(bounds.Right, bounds.Top, 100, 100)) != null)
            throw new InvalidOperationException("Pointer recovery must stay inside both Center and the active cursor clip");
        var pose = new float[PaneScaler.PoseValuesPerPane * 2];
        SetPane(pose, 0, -1, 1, 1, 1);
        var desktop = new ProjectedWindows(1, bounds, true);
        desktop.Present(pose, pose);
        for (int y = 0; y < bounds.Height; y++)
        for (int x = 0; x < bounds.Width; x++)
        {
            var (zone, uv) = desktop.Hit(new Point(x, y), bounds.Size);
            var expected = new Point(bounds.Left + x, bounds.Top + y);
            if (zone != 0 || ProjectedWindows.PixelAt(bounds, uv) != expected)
                throw new InvalidOperationException($"Projected pixel ({x}, {y}) missed desktop pixel {expected}");
        }
        if (ProjectedWindows.PixelAt(bounds, Vector2.One) != new Point(bounds.Right - 1, bounds.Bottom - 1))
            throw new InvalidOperationException("The UV edge escaped the source rectangle");

        var scaled = new PaneLayout(screen, new Rectangle(10, 20, 4, 3), new Rectangle(-1600, -400, 8, 6));
        if (scaled.SourcePoint(new Point(10, 20)) != new Point(-1599, -399) ||
            scaled.SourcePoint(new Point(13, 22)) != new Point(-1593, -395))
            throw new InvalidOperationException("Scaled pane input did not map to the sampled pixel centers");

        SetPane(pose, 0, -1, 0, 1, 1);
        SetPane(pose, 1, 0, 1, 1, 2);
        var layouts = new[] {
            new PaneLayout(screen, Rectangle.Empty, new Rectangle(-100, 0, 100, 100)),
            new PaneLayout(screen, Rectangle.Empty, new Rectangle(200, -80, 100, 200))
        };
        var projection = new PointerProjection(pose, 2);
        Point? Cross(bool manual) => projection.FindCrossing(0, new Point(-1, 49), new Point(0, 49),
            layouts, [false, manual]);
        // Screen fraction .495 on an edge that recedes from depth 1 to 2
        // corresponds to a texture fraction of .495 / (2 - .495).
        if (Cross(false) != new Point(200, -15) || Cross(true) != null)
            throw new InvalidOperationException("Perspective crossing or manual-desktop exclusion failed");

        using var projector = new Form { ClientSize = new Size(bounds.Width * 2, bounds.Height) };
        using var source = new MouseWindow { FormBorderStyle = FormBorderStyle.None,
            StartPosition = FormStartPosition.Manual, Bounds = new Rectangle(new Point(-9000, -9000), bounds.Size) };
        SetPane(pose, 1, 0, 1, 1, 1);
        var windows = new ProjectedWindows(2, bounds, false);
        windows.Present(pose, pose);
        windows.Assign(1, source.Handle);
        windows.Motion(projector, new MouseEventArgs(MouseButtons.None, 0,
            projector.ClientSize.Width - 1, projector.ClientSize.Height - 1, 0));
        Application.DoEvents();
        if (source.LastMotion != new Point(source.ClientSize.Width - 1, source.ClientSize.Height - 1))
            throw new InvalidOperationException($"Last source pixel received mouse move at {source.LastMotion}");
        Console.WriteLine("Projected hit mapping, perspective seam, manual placement and native mouse dispatch passed.");
    }

    internal static void SetPane(float[] pose, int pane, float left, float right, float topDepth, float bottomDepth)
    {
        for (int vertex = 0; vertex < 4; vertex++)
        {
            int offset = pane * PaneScaler.PoseValuesPerPane + vertex * PaneScaler.TrackedVertexValues;
            bool bottom = vertex % 2 == 0;
            float depth = bottom ? bottomDepth : topDepth;
            pose[offset] = (vertex < 2 ? left : right) * depth;
            pose[offset + 1] = bottom ? -depth : depth;
            pose[offset + 2] = 1;
            pose[offset + 3] = depth;
            pose[offset + 4] = vertex / 2;
        }
    }

    private sealed class MouseWindow : Form
    {
        public Point? LastMotion { get; private set; }
        protected override void WndProc(ref Message message)
        {
            if (message.Msg == 0x0200)
                LastMotion = new Point(unchecked((short)(int)message.LParam), unchecked((short)((int)message.LParam >> 16)));
            base.WndProc(ref message);
        }
    }
}
