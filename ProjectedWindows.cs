using System.Numerics;
using System.Runtime.InteropServices;
using Vortice.Direct3D11;

namespace Vrm;

// The compositor publishes only a pose that it has actually presented. Clicks and
// drops use the same triangle strip and perspective division as the GPU.
internal sealed class ProjectedWindows(int count, Rectangle desktopBounds, bool virtualHome)
{
    public const int Bind = 0x8060, HitTest = 0x8061, Pick = 0x8062, Move = 0x8063;
    private readonly nint[] sources = new nint[count];
    private int mainZone;
    public int MainZone
    {
        get => Volatile.Read(ref mainZone);
        set
        {
            if (value == MainZone) return;
            CancelMouseInput();
            Volatile.Write(ref mainZone, value);
        }
    }
    private Action<Bitmap>? backdropRequest;
    public bool NeedsBackdrop => Volatile.Read(ref backdropRequest) != null;
    public void RequestBackdrop(Action<Bitmap> receive) => Interlocked.Exchange(ref backdropRequest, receive);

    public void SampleBackdrop(ID3D11Device device, ID3D11DeviceContext context, ID3D11Texture2D frame, PaneScaler scaler)
    {
        var receive = Interlocked.Exchange(ref backdropRequest, null);
        if (receive == null) return;
        var desc = frame.Description;
        desc.Width = 48;
        desc.Height = 32;
        desc.BindFlags = BindFlags.RenderTarget;
        desc.MiscFlags = ResourceOptionFlags.None;
        using var reduced = device.CreateTexture2D(desc);
        using var smallTarget = device.CreateRenderTargetView(reduced);
        using var frameView = device.CreateShaderResourceView(frame);
        scaler.Draw(context, smallTarget, frameView, new Rectangle(0, 0, (int)desc.Width, (int)desc.Height));
        desc.Usage = ResourceUsage.Staging;
        desc.BindFlags = BindFlags.None;
        desc.MiscFlags = ResourceOptionFlags.None;
        desc.CPUAccessFlags = CpuAccessFlags.Read;
        using var staging = device.CreateTexture2D(desc);
        context.CopyResource(staging, reduced);
        var data = context.Map(staging, 0, MapMode.Read);
        var colors = new Bitmap((int)desc.Width, (int)desc.Height);
        try
        {
            for (int y = 0; y < colors.Height; y++)
                for (int x = 0; x < colors.Width; x++)
                {
                    int offset = y * (int)data.RowPitch + x * 4;
                    colors.SetPixel(x, y, Color.FromArgb(Marshal.ReadInt32(data.DataPointer, offset) | unchecked((int)0xff000000)));
                }
        }
        finally { context.Unmap(staging, 0); }
        receive(colors);
    }
    private readonly nint host = nint.Parse(Environment.GetEnvironmentVariable("VRM_ZONE_HOST") ?? "0");
    private sealed record PresentedPose(float[] Full, float[] Displayed);
    private PresentedPose? presented;
    private float[]? gestureScales;
    public WindowGestures Gestures { get; } = new();
    public float[]? GestureScales => Volatile.Read(ref gestureScales);
    public sealed record DragPreview(int Zone, nint Window, bool Desktop, Rectangle Bounds);
    private DragPreview? dragPreview;
    private DragPreview? dragStart;
    public DragPreview? Preview => Volatile.Read(ref dragPreview);
    private Point pressed;
    private nint target;
    private int pressedZone = -1;
    private MouseButtons pressedButton;
    private Point? desktopDown;
    private System.Windows.Forms.Timer? wheelRegionTimer;
    public volatile bool Hidden;
    public nint Source(int index) => Volatile.Read(ref sources[index]);
    public void Chosen(int zone, nint hwnd) => PostMessage(host, hwnd == 0 ? 0x806b : Move, zone, hwnd);
    public void Assign(int index, nint hwnd)
    {
        if ((uint)index >= sources.Length || Source(index) == hwnd) return;
        if (index == pressedZone) CancelMouseInput();
        Volatile.Write(ref sources[index], hwnd);
        ResizeGesture(index, 1f);
    }
    public void Present(float[] fullPose, float[] displayedPose)
    {
        if (presented is not { } current || current.Full != fullPose || current.Displayed != displayedPose)
            Volatile.Write(ref presented, new PresentedPose(fullPose, displayedPose));
    }

    public bool ResizeGesture(int index, float scale)
    {
        var previous = GestureScales;
        if ((previous?[index] ?? 1f) == scale) return false;
        var next = previous is null ? Enumerable.Repeat(1f, count).ToArray() : (float[])previous.Clone();
        next[index] = scale;
        Volatile.Write(ref gestureScales, Array.TrueForAll(next, value => value == 1f) ? null : next);
        return true;
    }

    public void MoveGesture(int from, int to, nint hwnd)
    {
        if (hwnd != 0 && Source(from) == hwnd && IsWindow(hwnd) && !IsIconic(hwnd))
            PostMessage(host, Move, to, hwnd);
    }

    public static float[] ScalePose(float[] pose, float[] scales)
    {
        var result = (float[])pose.Clone();
        for (int zone = 0; zone < scales.Length; zone++)
        {
            float scale = scales[zone];
            if (scale == 1f) continue;
            var center = Center(pose, zone);
            int start = zone * PaneScaler.PoseValuesPerPane;
            int vertices = PaneScaler.IsCurved(pose, zone) ? PaneScaler.MaxTrackedVertices : 4;
            for (int i = start; i < start + vertices * 5; i += 5)
            {
                float w = pose[i + 3];
                result[i] = scale * pose[i] + (1 - scale) * center.X * w;
                result[i + 1] = scale * pose[i + 1] + (1 - scale) * center.Y * w;
            }
        }
        return result;
    }
    public nint Midpoint(int zone, Size size)
    {
        var pose = Volatile.Read(ref presented)?.Displayed;
        if (pose == null || (uint)zone >= count || Hidden) return -1;
        var center = Center(pose, zone);
        return Pack(new Point((int)((1 + center.X) * size.Width / 2),
                              (int)((1 - center.Y) * size.Height / 2)));
    }

    private static Vector2 Center(float[] pose, int zone)
    {
        int start = zone * PaneScaler.PoseValuesPerPane;
        int columns = PaneScaler.IsCurved(pose, zone) ? PaneScaler.MaxTrackedVertices / 2 : 2;
        int a = start + (columns - 1) / 2 * 10, b = start + columns / 2 * 10;
        float Sum(int k) => pose[a + k] + pose[a + 5 + k] + pose[b + k] + pose[b + 5 + k];
        float w = Sum(3);
        return new Vector2(Sum(0) / w, Sum(1) / w);
    }

    private static float Cross(Vector2 a, Vector2 b) => a.X * b.Y - a.Y * b.X;
    public (int Zone, Vector2 UV) Hit(Point point, Size size, bool fullZone = false)
    {
        var published = Volatile.Read(ref presented);
        var pose = fullZone ? published?.Full : published?.Displayed;
        if (pose == null || Hidden || size.Width <= 0 || size.Height <= 0) return (-1, default);
        var pixel = new Vector2(2f * (point.X + .5f) / size.Width - 1, 1 - 2f * (point.Y + .5f) / size.Height);
        for (int order = 0; order < count; order++)
        {
            int pane = (count - order) % count;
            int start = pane * PaneScaler.PoseValuesPerPane;
            int vertices = PaneScaler.IsCurved(pose, pane) ? PaneScaler.MaxTrackedVertices : 4;
            Vector2 Position(int k) => new Vector2(pose[k], pose[k + 1]) / pose[k + 3];
            var middle = Position(start);
            var last = Position(start + 5);
            for (int vertex = 0; vertex < vertices - 2; vertex++)
            {
                int i = start + vertex * 5;
                // Consecutive triangles in the strip share two projected vertices.
                var a = middle;
                middle = last;
                last = Position(i + 10);
                var b = middle - a;
                var c = last - a;
                float area = Cross(b, c);
                if (!float.IsFinite(area) || Math.Abs(area) < 1e-9f) continue;
                float y = Cross(pixel - a, c) / area, z = Cross(b, pixel - a) / area, x = 1 - y - z;
                if (!(x >= 0 && y >= 0 && z >= 0)) continue;
                x /= pose[i + 3]; y /= pose[i + 8]; z /= pose[i + 13];
                float inv = 1 / (x + y + z);
                var uv = new Vector2((pose[i + 4] * x + pose[i + 9] * y + pose[i + 14] * z) * inv,
                    ((vertex & 1) == 0 ? x + z : y) * inv);
                float fit = pose[start + 2];
                if (fit > 0) uv = (uv - new Vector2(.5f)) * new Vector2(Math.Max(1, 1 / fit), Math.Max(1, fit)) + new Vector2(.5f);
                if (!float.IsFinite(uv.X) || !float.IsFinite(uv.Y)) continue;
                return (pane, uv);
            }
        }
        return (-1, default);
    }

    public void Down(Form form, MouseEventArgs e)
    {
        if (pressedButton != MouseButtons.None) return;
        var (zone, uv) = Hit(e.Location, form.ClientSize);
        if (zone < 0) return;
        pressed = e.Location;
        if ((Control.ModifierKeys & Keys.Control) != 0 && e.Button == MouseButtons.Left)
        {
            PostMessage(host, Pick, zone, 0);
            return;
        }
        pressedZone = zone;
        pressedButton = e.Button;
        if (zone == MainZone)
        {
            if (!Inside(uv)) return;
            desktopDown = DesktopPoint(form, uv);
            if (e.Button == MouseButtons.Left)
            {
                var (real, hit) = UnderProjector(form.Handle, desktopDown.Value);
                if (real != 0 && real != GetShellWindow() && GetWindowTextLength(real) > 0 &&
                    GetWindow(real, 4) == 0 && (GetWindowLong(real, -20) & 0x80) == 0)
                    PrepareDrag(real, zone, desktopDown.Value, form.ClientSize, hit);
            }
            return;
        }
        nint hwnd = Source(zone);
        if (hwnd == 0 || !IsWindow(hwnd)) return;
        var screen = SourcePoint(hwnd, uv);
        if (screen is null) return;
        target = hwnd;
        desktopDown = screen;
        if (e.Button == MouseButtons.Left)
            PrepareDrag(hwnd, zone, screen.Value, form.ClientSize);
    }

    private void PrepareDrag(nint hwnd, int zone, Point native, Size output, nint? hit = null)
    {
        if ((Control.ModifierKeys & Keys.Alt) == 0)
        {
            if (hit == null && SendMessageTimeout(hwnd, 0x84, 0, Pack(native), 2, 45, out var part) != 0)
                hit = part;
            if (hit != 2) return;
        }
        if (SourceBounds(hwnd) is not Rectangle window || window.Width <= 0 || window.Height <= 0) return;
        var pose = Volatile.Read(ref presented)?.Displayed;
        if (pose == null) return;
        int start = zone * PaneScaler.PoseValuesPerPane;
        int vertices = PaneScaler.IsCurved(pose, zone) ? PaneScaler.MaxTrackedVertices : 4;
        var min = new Vector2(float.PositiveInfinity);
        var max = new Vector2(float.NegativeInfinity);
        for (int i = start; i < start + vertices * 5; i += 5)
        {
            var point = new Vector2(pose[i], pose[i + 1]) / pose[i + 3];
            min = Vector2.Min(min, point);
            max = Vector2.Max(max, point);
        }
        var extent = (max - min) * new Vector2(output.Width, output.Height) * .5f;
        float fit = pose[start + 2];
        if (fit > 0) extent /= new Vector2(Math.Max(1, 1 / fit), Math.Max(1, fit));
        bool desktop = zone == MainZone;
        var source = desktop ? desktopBounds.Size : window.Size;
        float scale = Math.Min(extent.X / source.Width, extent.Y / source.Height);
        if (!float.IsFinite(scale) || scale <= 0) return;
        var bounds = new Rectangle(pressed.X - (int)((native.X - window.X) * scale),
            pressed.Y - (int)((native.Y - window.Y) * scale),
            Math.Max(1, (int)(window.Width * scale)), Math.Max(1, (int)(window.Height * scale)));
        dragStart = new(zone, hwnd, desktop, bounds);
    }

    public bool CancelMouseInput()
    {
        bool redraw = Preview != null;
        Volatile.Write(ref dragPreview, null);
        dragStart = null;
        target = 0;
        desktopDown = null;
        pressedZone = -1;
        pressedButton = MouseButtons.None;
        return redraw;
    }

    public bool Up(Form form, MouseEventArgs e)
    {
        if (e.Button != pressedButton) return false;
        var drag = dragStart;
        bool dragged = Preview != null || (drag != null && PastDragThreshold(e.Location));
        int from = pressedZone;
        var startPoint = desktopDown;
        var app = target;
        bool redraw = CancelMouseInput();
        var (zone, uv) = Hit(e.Location, form.ClientSize);
        if (dragged && drag != null)
        {
            if (zone < 0 || !CanDrag(drag)) return redraw;
            if (zone != from)
                PostMessage(host, Move, zone, drag.Window);
            else if (drag.Desktop && Inside(uv) && startPoint is Point start)
                MoveOnDesktop(drag.Window, start, DesktopPoint(form, uv));
        }
        else if (startPoint is Point native && from == MainZone && zone == MainZone && Inside(uv))
        {
            Point end = DesktopPoint(form, uv);
            if (virtualHome)
            {
                var original = Cursor.Position;
                form.Capture = false;
                // Keep the round trip to the virtual display in one input batch.
                if (!DesktopInput.Gesture(native, end, e.Button, original))
                    DesktopInput.SetCursorPos(original.X, original.Y);
            }
            else
                DesktopGesture(form, native, end, e.Button);
        }
        else if (app != 0 && zone == from && Source(zone) == app && startPoint is Point start &&
                 SourcePoint(app, uv) is Point end)
        {
            SetForegroundWindow(app);
            SetWindowPos(app, 0, 0, 0, 0, 0, 0x13);
            DesktopGesture(form, start, end, e.Button);
        }
        else if (from >= 0 && zone == from && zone != MainZone && Source(zone) == 0 && e.Button == MouseButtons.Left &&
                 !PastDragThreshold(e.Location))
            PostMessage(host, Pick, zone, 0);
        return redraw;
    }

    private bool PastDragThreshold(Point point)
    {
        var threshold = SystemInformation.DragSize;
        return Math.Abs(point.X - pressed.X) >= (threshold.Width + 1) / 2 ||
               Math.Abs(point.Y - pressed.Y) >= (threshold.Height + 1) / 2;
    }

    private bool CanDrag(DragPreview drag) => !Hidden && IsWindow(drag.Window) && !IsIconic(drag.Window) &&
        (drag.Desktop ? drag.Zone == MainZone && Array.IndexOf(sources, drag.Window) < 0
                      : drag.Zone != MainZone && Source(drag.Zone) == drag.Window);

    private static void MoveOnDesktop(nint hwnd, Point start, Point end)
    {
        if (!GetWindowRect(hwnd, out var window)) return;
        if (IsZoomed(hwnd))
        {
            float anchor = (float)(start.X - window.Left) / Math.Max(1, window.Right - window.Left);
            DesktopInput.ShowWindow(hwnd, 9); // SW_RESTORE
            if (!GetWindowRect(hwnd, out var restored)) return;
            window.Left = start.X - (int)((restored.Right - restored.Left) * anchor);
        }
        SetWindowPos(hwnd, 0, window.Left + end.X - start.X, window.Top + end.Y - start.Y, 0, 0, 0x5);
        SetForegroundWindow(hwnd);
    }

    public void Wheel(Form form, Point location, int message, nint wheelData)
    {
        if (Preview != null) return;
        var (zone, uv) = Hit(location, form.ClientSize);
        if (zone < 0 || !Inside(uv)) return;
        nint hwnd = zone == MainZone ? 0 : Source(zone);
        Point point;
        if (zone == MainZone)
            point = DesktopPoint(form, uv);
        else if (hwnd != 0 && !IsIconic(hwnd) && SourcePoint(hwnd, uv) is Point native)
        {
            // The capture source can sit below unrelated native windows.
            SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x13); // HWND_TOP, no move, resize or activation
            point = native;
        }
        else return;
        bool covered = form.Bounds.Contains(point);
        if (covered && !OpenInputHole(form, point, point)) return;
        nint control = WindowFromPoint(point);
        if (control == 0 || control == form.Handle ||
            (hwnd != 0 && GetAncestor(control, 2) != hwnd && GetAncestor(control, 3) != hwnd))
        {
            if (covered) SetWindowRgn(form.Handle, 0, false);
            return;
        }
        // Let Windows perform its normal wheel routing. Chromium can dispatch a
        // manually posted wheel twice when the captured window is inactive.
        DesktopInput.Scroll(point, (short)((long)wheelData >> 16), Cursor.Position,
            horizontal: message == 0x020e, projected: true);
        if (covered)
        {
            if (wheelRegionTimer == null)
            {
                wheelRegionTimer = new System.Windows.Forms.Timer { Interval = 55 };
                wheelRegionTimer.Tick += (_, _) =>
                {
                    wheelRegionTimer.Stop();
                    if (form.IsHandleCreated) SetWindowRgn(form.Handle, 0, false);
                };
                form.FormClosed += (_, _) => wheelRegionTimer.Dispose();
            }
            wheelRegionTimer.Stop();
            wheelRegionTimer.Start();
        }
    }

    public bool Motion(Form form, MouseEventArgs e)
    {
        if (dragStart is { } drag)
        {
            if (!CanDrag(drag)) return CancelMouseInput();
            if (Preview == null && !PastDragThreshold(e.Location)) return false;
            var bounds = drag.Bounds;
            bounds.Offset(e.X - pressed.X, e.Y - pressed.Y);
            if (Preview?.Bounds == bounds) return false;
            Volatile.Write(ref dragPreview, drag with { Bounds = bounds });
            return true;
        }
        var (zone, uv) = Hit(e.Location, form.ClientSize);
        if (zone < 0 || zone == MainZone || pressedButton != MouseButtons.None) return false;
        nint hwnd = Source(zone);
        if (hwnd != 0 && SourcePoint(hwnd, uv) is Point point)
        {
            nint child = ChildAt(hwnd, point);
            ScreenToClient(child, ref point);
            PostMessage(child, 0x200, 0, Pack(point));
        }
        return false;
    }

    private static bool Inside(Vector2 uv) => uv.X is >= 0 and <= 1 && uv.Y is >= 0 and <= 1;
    private Point DesktopPoint(Form form, Vector2 uv)
    {
        var bounds = virtualHome ? desktopBounds : form.Bounds;
        return PixelAt(bounds, uv);
    }

    // Hit() returns texture coordinates at pixel centers. UV=1 is the outer edge.
    internal static Point PixelAt(Rectangle bounds, Vector2 uv) => new(
        bounds.X + Math.Min((int)(uv.X * bounds.Width), bounds.Width - 1),
        bounds.Y + Math.Min((int)(uv.Y * bounds.Height), bounds.Height - 1));
    private (nint Window, nint Hit) UnderProjector(nint projector, Point p)
    {
        for (nint w = GetTopWindow(0); w != 0; w = GetWindow(w, 2))
        {
            if (w == projector || Array.IndexOf(sources, w) >= 0 || !IsWindowVisible(w) || IsIconic(w) || !GetWindowRect(w, out var r) ||
                p.X < r.Left || p.X >= r.Right || p.Y < r.Top || p.Y >= r.Bottom) continue;
            if (DwmGetCloaked(w, 14, out int cloaked, 4) == 0 && cloaked != 0) continue;
            if (SendMessageTimeout(w, 0x84, 0, Pack(p), 2, 40, out var hit) != 0 && hit > 0) return (w, hit);
        }
        return default;
    }
    private static bool OpenInputHole(Form form, Point start, Point end)
    {
        var local = form.PointToClient(start);
        var last = form.PointToClient(end);
        var region = CreateRectRgn(0, 0, form.Width, form.Height);
        var hole = CreateRectRgn(Math.Min(local.X, last.X) - 3, Math.Min(local.Y, last.Y) - 3,
            Math.Max(local.X, last.X) + 4, Math.Max(local.Y, last.Y) + 4);
        CombineRgn(region, region, hole, 4);
        DeleteObject(hole);
        if (SetWindowRgn(form.Handle, region, false) != 0) return true;
        DeleteObject(region);
        return false;
    }

    private void DesktopGesture(Form form, Point start, Point end, MouseButtons button)
    {
        bool underProjector = form.Bounds.Contains(start) || form.Bounds.Contains(end);
        if (underProjector && !OpenInputHole(form, start, end)) return;
        if (underProjector) wheelRegionTimer?.Stop();
        var original = Cursor.Position;
        form.Capture = false;
        try
        {
            DesktopInput.Gesture(start, end, button);
            // Input is queued. Keep the native hit-test open until Windows processes it.
            var timer = new System.Windows.Forms.Timer { Interval = 55 };
            timer.Tick += (_, _) =>
            {
                timer.Dispose();
                if (underProjector && wheelRegionTimer?.Enabled != true && !form.IsDisposed && form.IsHandleCreated)
                    SetWindowRgn(form.Handle, 0, false);
                if (Cursor.Position == end) DesktopInput.SetCursorPos(original.X, original.Y);
            };
            timer.Start();
        }
        catch
        {
            if (underProjector) SetWindowRgn(form.Handle, 0, false);
            throw;
        }
    }

    private static Point? SourcePoint(nint hwnd, Vector2 uv)
    {
        if (!Inside(uv) || !IsWindow(hwnd)) return null;
        if (SourceBounds(hwnd) is not { Width: > 0, Height: > 0 } rect) return null;
        return PixelAt(rect, uv);
    }

    private static Rectangle? SourceBounds(nint hwnd) =>
        DwmGetWindowAttribute(hwnd, 9, out var rect, 16) == 0 || GetWindowRect(hwnd, out rect)
            ? Rectangle.FromLTRB(rect.Left, rect.Top, rect.Right, rect.Bottom) : null;
    private static nint ChildAt(nint hwnd, Point screen)
    {
        while (true)
        {
            var local = screen;
            if (!ScreenToClient(hwnd, ref local)) return hwnd;
            var child = ChildWindowFromPointEx(hwnd, local, 7);
            if (child == 0 || child == hwnd) return hwnd;
            hwnd = child;
        }
    }
    [DllImport("user32.dll")] private static extern bool SetWindowPos(nint hwnd, nint after, int x, int y, int width, int height, uint flags);
    private static nint Pack(Point p) => (p.Y << 16) | (p.X & 0xffff);
    [StructLayout(LayoutKind.Sequential)] private struct Rect { public int Left, Top, Right, Bottom; }
    [DllImport("dwmapi.dll")] private static extern int DwmGetWindowAttribute(nint hwnd, int key, out Rect rect, int size);
    [DllImport("user32.dll")] private static extern bool GetWindowRect(nint hwnd, out Rect rect);
    [DllImport("user32.dll")] private static extern bool ScreenToClient(nint hwnd, ref Point point);
    [DllImport("user32.dll")] private static extern nint ChildWindowFromPointEx(nint hwnd, Point point, uint flags);
    [DllImport("user32.dll")] private static extern nint SendMessageTimeout(nint hwnd, uint msg, nint w, nint l, uint flags, uint timeout, out nint result);
    [DllImport("user32.dll")] private static extern bool PostMessage(nint hwnd, int msg, nint w, nint l);
    [DllImport("user32.dll")] private static extern bool IsWindow(nint hwnd);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(nint hwnd);
    [DllImport("user32.dll")] private static extern bool IsIconic(nint hwnd);
    [DllImport("user32.dll")] private static extern bool IsZoomed(nint hwnd);
    [DllImport("user32.dll", EntryPoint = "GetWindowLongW")] private static extern int GetWindowLong(nint hwnd, int index);
    [DllImport("user32.dll", EntryPoint = "GetWindowTextLengthW")] private static extern int GetWindowTextLength(nint hwnd);
    [DllImport("user32.dll")] private static extern nint GetShellWindow();
    [DllImport("user32.dll")] private static extern nint GetTopWindow(nint hwnd);
    [DllImport("user32.dll")] private static extern nint GetWindow(nint hwnd, uint relation);
    [DllImport("dwmapi.dll", EntryPoint = "DwmGetWindowAttribute")] private static extern int DwmGetCloaked(nint hwnd, int key, out int value, int size);
    [DllImport("gdi32.dll")] private static extern nint CreateRectRgn(int l, int t, int r, int b);
    [DllImport("gdi32.dll")] private static extern int CombineRgn(nint dst, nint first, nint second, int op);
    [DllImport("gdi32.dll")] private static extern bool DeleteObject(nint h);
    [DllImport("user32.dll")] private static extern int SetWindowRgn(nint hwnd, nint region, bool redraw);
    [DllImport("user32.dll")] private static extern bool SetForegroundWindow(nint hwnd);
    [DllImport("user32.dll")] private static extern nint WindowFromPoint(Point point);
    [DllImport("user32.dll")] private static extern nint GetAncestor(nint hwnd, uint flags);
}
