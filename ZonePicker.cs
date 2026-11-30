using System.Drawing.Drawing2D;
using System.Runtime.InteropServices;
using System.Text;

namespace Vrm;

internal sealed class ZonePicker : Form
{
    private sealed class Tile(nint hwnd, string title, Image icon)
    {
        public readonly nint Source = hwnd;
        public readonly string Title = title;
        public readonly Image Icon = icon;
        public nint Thumbnail;
        public float Aspect = 1.6f;
        public Rectangle Bounds, Preview;
    }
    private sealed class PickerAccessibility(ZonePicker picker) : ControlAccessibleObject(picker)
    {
        public override AccessibleRole Role => AccessibleRole.List;
        public override int GetChildCount() => picker.tiles.Count + (picker.desktopButton is null ? 0 : 1);
        public override AccessibleObject? GetChild(int index) => (uint)index < picker.tiles.Count
            ? new TileAccessibility(picker, index)
            : index == picker.tiles.Count ? picker.desktopButton?.AccessibilityObject : null;
    }

    private sealed class TileAccessibility(ZonePicker picker, int index) : AccessibleObject
    {
        private Tile Tile => picker.tiles[index];
        public override string? Name { get => Tile.Title; set { } }
        public override AccessibleObject Parent => picker.AccessibilityObject;
        public override AccessibleRole Role => AccessibleRole.ListItem;
        public override string DefaultAction => "Select";
        public override Rectangle Bounds => Tile.Bounds.IsEmpty ? Rectangle.Empty : picker.RectangleToScreen(Tile.Bounds);
        public override AccessibleStates State => AccessibleStates.Selectable |
            (index == picker.selected && picker.desktopButton?.Focused != true
                ? AccessibleStates.Selected | AccessibleStates.Focused : 0) |
            (Tile.Bounds.IsEmpty ? AccessibleStates.Offscreen : 0);
        public override void DoDefaultAction() => picker.Accept(index);
    }
    protected override AccessibleObject CreateAccessibilityInstance() => new PickerAccessibility(this);
    private readonly List<Tile> tiles = [];
    private readonly Action<nint> choose;
    private readonly Rectangle area;
    private readonly Button? desktopButton;
    private readonly bool solid = WorkspaceTheme.SolidDark;
    private Bitmap? backdrop;
    private int selected, first, last;
    private int Gap => Math.Max(10, DeviceDpi / 9);
    private int Header => Math.Max(29, DeviceDpi / 3);
    private int HintHeight => Font.Height + Gap / 2;
    private const string ShortcutHint = "Arrows to move · Enter to select · Esc to close";

    public ZonePicker(Rectangle output, string role, bool allowDesktop, Action<nint> choose)
    {
        area = output;
        this.choose = choose;
        StartPosition = FormStartPosition.Manual;
        FormBorderStyle = FormBorderStyle.None;
        ShowInTaskbar = false;
        TopMost = true;
        DoubleBuffered = true;
        BackColor = WorkspaceTheme.Surface;
        Text = $"Choose a source for {role}";
        AccessibleName = Text;
        AccessibleDescription = ShortcutHint;
        if (allowDesktop)
        {
            desktopButton = WorkspaceTheme.CreateButton("Windows desktop");
            desktopButton.TabStop = false;
            desktopButton.Click += (_, _) => { Close(); choose(0); };
            desktopButton.GotFocus += (_, _) => Invalidate();
            desktopButton.LostFocus += (_, _) => Invalidate();
            Controls.Add(desktopButton);
        }
        Bounds = new Rectangle(output.X + output.Width / 40, output.Y + output.Height / 10, output.Width * 19 / 20, output.Height * 4 / 5);
    }

    protected override void OnLoad(EventArgs e)
    {
        base.OnLoad(e);
        DesktopInput.SetWindowDisplayAffinity(Handle, 0x11);
        string wallpaper = Environment.GetEnvironmentVariable("VRM_WALLPAPER_WINDOW") ?? "";
        uint.TryParse(Environment.GetEnvironmentVariable("VRM_WORKSPACE_HOST_PID"), out uint host);
        EnumWindows((w, _) =>
        {
            GetWindowThreadProcessId(w, out uint pid);
            if (pid == host || pid == Environment.ProcessId || !IsWindowVisible(w) || GetWindow(w, 4) != 0 ||
                (GetWindowLongPtr(w, -20).ToInt64() & 0x80) != 0 || w == GetShellWindow()) return true;
            if (DwmGetWindowAttribute(w, 14, out int cloaked, 4) == 0 && cloaked != 0) return true;
            var text = new StringBuilder(512);
            if (GetWindowText(w, text, text.Capacity) == 0 || text.ToString() == wallpaper) return true;
            var windowClass = new StringBuilder(128);
            GetClassName(w, windowClass, windowClass.Capacity);
            if (windowClass.ToString() is "Progman" or "WorkerW" or "Shell_TrayWnd" or "Shell_SecondaryTrayWnd") return true;
            var tile = new Tile(w, text.ToString(), IconFor(w));
            if (DwmRegisterThumbnail(Handle, w, out tile.Thumbnail) == 0 &&
                DwmQueryThumbnailSourceSize(tile.Thumbnail, out var size) == 0 && size.Height > 0)
                tile.Aspect = Math.Clamp((float)size.Width / size.Height, .55f, 2.35f);
            tiles.Add(tile);
            return true;
        }, 0);
        int rounded = 2;
        DwmSetWindowAttribute(Handle, 33, ref rounded, 4);
        LayoutTiles();
    }

    private void LayoutTiles()
    {
        int gap = Gap, available = area.Width * 19 / 20 - gap * 4;
        int maxH = area.Height * 4 / 5;
        int chromeHeight = Header + HintHeight + 3 * gap + (desktopButton is null ? 0 : desktopButton.PreferredSize.Height + gap);
        int height = Math.Max(55, Math.Min(area.Height / 3, DeviceDpi * 3));
        int header = Header, minWidth = Math.Min(available, gap * 8);
        bool Fits(int candidate)
        {
            int limit = (maxH - chromeHeight) / (candidate + header + gap);
            if (limit < 1) return false;
            int used = 0, count = 1;
            for (int i = first; i < tiles.Count; i++)
            {
                int width = Math.Clamp((int)(candidate * tiles[i].Aspect), minWidth, available);
                if (used > 0 && used + width > available)
                {
                    if (++count > limit) return false;
                    used = 0;
                }
                used += width + gap;
            }
            return true;
        }
        int minHeight = DeviceDpi;
        if (height > minHeight && !Fits(height))
        {
            // Shorter tiles can only reduce the required rows. Search the same six-pixel steps.
            int low = 1, high = (height - minHeight + 5) / 6;
            while (low < high)
            {
                int middle = (low + high) / 2;
                if (Fits(height - 6 * middle)) high = middle;
                else low = middle + 1;
            }
            height = Math.Max(minHeight, height - 6 * low);
        }
        int rowLimit = Math.Max(1, (maxH - chromeHeight) / (height + header + gap));
        List<List<(Tile Tile, int Width)>> rows = [[]];
        int usedWidth = 0;
        for (int i = first; i < tiles.Count; i++)
        {
            var tile = tiles[i];
            int width = Math.Clamp((int)(height * tile.Aspect), minWidth, available);
            if (usedWidth > 0 && usedWidth + width > available)
            {
                if (rows.Count == rowLimit) break;
                rows.Add([]);
                usedWidth = 0;
            }
            rows[^1].Add((tile, width));
            usedWidth += width + gap;
        }
        int headingWidth = TextRenderer.MeasureText(Text, Font).Width;
        int hintWidth = TextRenderer.MeasureText(ShortcutHint, Font).Width;
        int minimumWidth = Math.Min(available, Math.Max(headingWidth, hintWidth));
        int contentW = Math.Max(minimumWidth, rows.Max(row => row.Sum(pair => pair.Width + gap) - gap)) + 4 * gap;
        int contentH = (tiles.Count == 0 ? Header + gap : rows.Count * (height + Header + gap)) + chromeHeight;
        Bounds = new Rectangle(area.X + (area.Width - contentW) / 2, area.Y + (area.Height - contentH) / 2, contentW, contentH);
        last = first + rows.Sum(row => row.Count) - 1;
        foreach (var tile in tiles) tile.Bounds = Rectangle.Empty;
        int y = gap * 2 + Header + HintHeight;
        foreach (var row in rows)
        {
            int x = (ClientSize.Width - row.Sum(pair => pair.Width + gap) + gap) / 2;
            foreach (var (tile, w) in row)
            {
                tile.Bounds = new Rectangle(x, y, w, height + Header);
                tile.Preview = new Rectangle(x + 2, y + Header, w - 4, height - 2);
                x += w + gap;
            }
            y += height + Header + gap;
        }
        if (desktopButton != null)
            desktopButton.Location = new Point(2 * gap, ClientSize.Height - gap - desktopButton.PreferredSize.Height);
        foreach (var tile in tiles.Where(t => t.Thumbnail != 0))
        {
            var r = tile.Preview;
            var props = new ThumbnailProperties { Flags = 1 | 8, Destination = new(r.Left, r.Top, r.Right, r.Bottom), Visible = !tile.Bounds.IsEmpty };
            if (DwmUpdateThumbnailProperties(tile.Thumbnail, ref props) != 0)
            {
                DwmUnregisterThumbnail(tile.Thumbnail);
                tile.Thumbnail = 0;
            }
        }
        Invalidate();
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        var g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        bool highContrast = SystemInformation.HighContrast;
        using var surface = new LinearGradientBrush(ClientRectangle,
            solid || highContrast ? WorkspaceTheme.Surface : WorkspaceTheme.Panel, WorkspaceTheme.Surface, 33);
        g.FillRectangle(surface, ClientRectangle);
        if (backdrop != null && !solid && !highContrast)
        {
            g.InterpolationMode = InterpolationMode.HighQualityBicubic;
            g.DrawImage(backdrop, new Rectangle(area.X - Left, area.Y - Top, area.Width, area.Height));
            using var tint = new SolidBrush(Color.FromArgb(225, WorkspaceTheme.Surface));
            g.FillRectangle(tint, ClientRectangle);
        }
        TextRenderer.DrawText(g, Text, Font, new Rectangle(2 * Gap, Gap, ClientSize.Width - 4 * Gap, Header),
            WorkspaceTheme.Text, TextFormatFlags.VerticalCenter | TextFormatFlags.SingleLine | TextFormatFlags.NoPrefix);
        TextRenderer.DrawText(g, ShortcutHint, Font, new Rectangle(2 * Gap, Gap + Header, ClientSize.Width - 4 * Gap, HintHeight),
            WorkspaceTheme.Muted, TextFormatFlags.VerticalCenter | TextFormatFlags.SingleLine | TextFormatFlags.EndEllipsis);
        if (tiles.Count == 0)
            TextRenderer.DrawText(g, "No available windows", Font, new Point(2 * Gap, Header + HintHeight + 2 * Gap), WorkspaceTheme.Muted);
        for (int i = first; i <= last && i < tiles.Count; i++)
        {
            var t = tiles[i]; var b = t.Bounds;
            using var path = new GraphicsPath();
            int corner = Math.Min(18, Gap);
            path.AddArc(b.X, b.Y, corner, corner, 180, 90); path.AddArc(b.Right - corner, b.Y, corner, corner, 270, 90);
            path.AddArc(b.Right - corner, b.Bottom - corner, corner, corner, 0, 90); path.AddArc(b.X, b.Bottom - corner, corner, corner, 90, 90); path.CloseFigure();
            bool active = i == selected && desktopButton?.Focused != true;
            using var card = new SolidBrush(active ? WorkspaceTheme.Accent : WorkspaceTheme.Panel);
            g.FillPath(card, path);
            if (active || highContrast)
            {
                using var pen = new Pen(active && !highContrast ? WorkspaceTheme.Accent : WorkspaceTheme.Outline, 2);
                g.DrawPath(pen, path);
            }
            int icon = Header / 2;
            g.DrawImage(t.Icon, new Rectangle(b.X + Gap / 2, b.Y + (Header - icon) / 2, icon, icon));
            TextRenderer.DrawText(g, t.Title, Font, new Rectangle(b.X + Gap + icon, b.Y, b.Width - icon - 2 * Gap, Header),
                active ? WorkspaceTheme.AccentText : WorkspaceTheme.Text,
                TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.SingleLine | TextFormatFlags.NoPrefix);
            if (t.Thumbnail == 0)
            {
                int side = Math.Min(64, t.Preview.Height / 2);
                g.DrawImage(t.Icon, new Rectangle(b.X + (b.Width - side) / 2, t.Preview.Y + (t.Preview.Height - side) / 2, side, side));
            }
        }
    }

    public void SetBackdrop(Bitmap bitmap)
    {
        if (IsDisposed) { bitmap.Dispose(); return; }
        backdrop?.Dispose();
        backdrop = bitmap;
        Invalidate();
    }

    private void SelectTile(int i)
    {
        if (tiles.Count == 0) return;
        if (desktopButton?.Focused == true) ActiveControl = null;
        selected = Math.Clamp(i, 0, tiles.Count - 1);
        if (selected < first || selected > last) { first = selected; LayoutTiles(); }
        AccessibilityNotifyClients(AccessibleEvents.Selection, selected);
        Invalidate();
    }
    protected override void OnMouseMove(MouseEventArgs e)
    {
        int i = tiles.FindIndex(t => t.Bounds.Contains(e.Location)); if (i >= 0 && i != selected) SelectTile(i);
    }
    protected override void OnMouseClick(MouseEventArgs e)
    {
        if (e.Button != MouseButtons.Left) return;
        int i = tiles.FindIndex(t => t.Bounds.Contains(e.Location)); if (i >= 0) Accept(i);
    }
    protected override void OnMouseWheel(MouseEventArgs e)
    {
        if (first > 0 || last < tiles.Count - 1) SelectTile(e.Delta < 0 ? last + 1 : first - 1);
    }
    protected override bool ProcessCmdKey(ref Message m, Keys key)
    {
        if (key == Keys.Escape) { Close(); return true; }
        if (key == (Keys.Control | Keys.D) && desktopButton != null) { desktopButton.PerformClick(); return true; }
        if (key == Keys.Enter && desktopButton?.Focused == true) { desktopButton.PerformClick(); return true; }
        if (tiles.Count == 0) return base.ProcessCmdKey(ref m, key);
        switch (key)
        {
            case Keys.Enter: Accept(selected); return true;
            case Keys.Tab when desktopButton?.Focused == true: SelectTile(0); return true;
            case Keys.Shift | Keys.Tab when desktopButton?.Focused == true: SelectTile(tiles.Count - 1); return true;
            case Keys.Tab when desktopButton != null && selected == tiles.Count - 1:
            case Keys.Shift | Keys.Tab when desktopButton != null && selected == 0:
                desktopButton.Focus();
                return true;
            case Keys.Right: case Keys.Tab: SelectTile((selected + 1) % tiles.Count); return true;
            case Keys.Left: case Keys.Shift | Keys.Tab: SelectTile((selected + tiles.Count - 1) % tiles.Count); return true;
            case Keys.Up:
            case Keys.Down:
                var b = tiles[selected].Bounds;
                var row = tiles.Select((t, i) => (t, i)).Where(p => !p.t.Bounds.IsEmpty && (key == Keys.Down ? p.t.Bounds.Top > b.Top : p.t.Bounds.Top < b.Top))
                    .OrderBy(p => Math.Abs(p.t.Bounds.Top - b.Top)).ThenBy(p => Math.Abs(p.t.Bounds.Left + p.t.Bounds.Width / 2 - b.Left - b.Width / 2)).ToList();
                if (row.Count > 0) SelectTile(row[0].i);
                return true;
            default: return base.ProcessCmdKey(ref m, key);
        }
    }
    private void Accept(int i)
    {
        var hwnd = tiles[i].Source;
        Close();
        if (hwnd == 0 || IsWindow(hwnd)) choose(hwnd);
    }
    protected override void Dispose(bool disposing)
    {
        if (disposing) { backdrop?.Dispose(); foreach (var t in tiles) { if (t.Thumbnail != 0) DwmUnregisterThumbnail(t.Thumbnail); t.Icon.Dispose(); } }
        tiles.Clear(); base.Dispose(disposing);
    }
    private static Image IconFor(nint w)
    {
        SendMessageTimeout(w, 0x7f, 2, 0, 2, 35, out var h);
        if (h == 0) h = GetClassLongPtr(w, -34);
        if (h == 0) h = GetClassLongPtr(w, -14);
        try { return h == 0 ? SystemIcons.Application.ToBitmap() : Icon.FromHandle(h).ToBitmap(); }
        catch (ArgumentException) { return SystemIcons.Application.ToBitmap(); }
    }
    [StructLayout(LayoutKind.Sequential)] private record struct Rect(int L, int T, int R, int B);
    [StructLayout(LayoutKind.Sequential)] private struct ThumbnailProperties { public int Flags; public Rect Destination, Source; public byte Opacity; public bool Visible, ClientOnly; }
    private delegate bool WindowEnum(nint w, nint state);
    [DllImport("user32.dll")] private static extern bool EnumWindows(WindowEnum cb, nint state);
    [DllImport("user32.dll")] private static extern nint GetShellWindow();
    [DllImport("user32.dll")] private static extern bool IsWindow(nint hwnd);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetClassName(nint hwnd, StringBuilder name, int size);
    [DllImport("user32.dll")] private static extern nint GetWindow(nint w, int cmd);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(nint w);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(nint w, out uint pid);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetWindowText(nint w, StringBuilder text, int size);
    [DllImport("user32.dll", EntryPoint = "GetWindowLongPtrW")] private static extern nint GetWindowLongPtr(nint w, int index);
    [DllImport("user32.dll", EntryPoint = "GetClassLongPtrW")] private static extern nint GetClassLongPtr(nint w, int index);
    [DllImport("user32.dll")] private static extern nint SendMessageTimeout(nint w, uint m, nint a, nint b, uint flags, uint timeout, out nint result);
    [DllImport("dwmapi.dll")] private static extern int DwmRegisterThumbnail(nint dst, nint source, out nint thumbnail);
    [DllImport("dwmapi.dll")] private static extern int DwmQueryThumbnailSourceSize(nint thumbnail, out Size size);
    [DllImport("dwmapi.dll")] private static extern int DwmUnregisterThumbnail(nint thumbnail);
    [DllImport("dwmapi.dll")] private static extern int DwmUpdateThumbnailProperties(nint thumbnail, ref ThumbnailProperties properties);
    [DllImport("dwmapi.dll")] private static extern int DwmGetWindowAttribute(nint w, int attr, out int value, int size);
    [DllImport("dwmapi.dll")] private static extern int DwmSetWindowAttribute(nint w, int attr, ref int value, int size);
}
