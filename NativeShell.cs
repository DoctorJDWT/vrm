using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;

namespace Vrm;

internal sealed class NativeShell : IDisposable
{
    private readonly nint projector;
    private readonly Rectangle output, center;
    private readonly bool physicalPrimary, canToggle;
    private readonly Func<bool> available;
    private readonly System.Windows.Forms.Timer timer = new() { Interval = 150 };
    private TrayMirror? mirror;
    private Point previous;
    private Rectangle? installedClip, previousClip;
    private long lastShell, nextMirror;
    private bool manual, capture, ignoreFlyout;
    private nint foreground;
    private bool flyout;
    public bool Active { get; private set; }

    internal static bool DesktopAvailable() => GetCursorPos(out _);

    public NativeShell(nint projector, Rectangle output, Rectangle center, bool physicalPrimary,
        bool canToggle, Func<bool> available)
    {
        this.projector = projector;
        this.output = output;
        this.center = center;
        this.physicalPrimary = physicalPrimary;
        this.canToggle = canToggle;
        this.available = available;
        timer.Tick += Update;
        if (physicalPrimary && canToggle) timer.Start();
    }

    public void Toggle(bool snipping)
    {
        if (!canToggle) return;
        if (Active) Return();
        else Enter(new Point(output.Left + output.Width / 2, output.Top + output.Height / 2), true, snipping);
    }

    public void EndCapture()
    {
        if (capture) Return();
    }

    private void Enter(Point target, bool user, bool snipping)
    {
        if (Active || Control.MouseButtons != MouseButtons.None || !GetCursorPos(out previous)) return;
        previousClip = DesktopInput.ReadPointerClip();
        if (previousClip is not Rectangle allowed || !allowed.Contains(output)) return;
        if (mirror != null && mirror.Bounds.Contains(previous))
            previous.Y = Math.Max(center.Top, mirror.Top - 8);
        Active = true;
        manual = user;
        capture = snipping;
        lastShell = Environment.TickCount64;
        if (!snipping && !SetWindowPos(projector, 1, 0, 0, 0, 0, 0x13))
        {
            Active = false;
            return;
        }
        if (!DesktopInput.SetPointerClip(output)) { Return(); return; }
        installedClip = output;
        if (!DesktopInput.SetCursorPos(target.X, target.Y)) Return();
    }

    private void Return()
    {
        if (!Active) return;
        if (installedClip != null && DesktopInput.ReadPointerClip() == installedClip)
        {
            DesktopInput.SetPointerClip(previousClip);
            DesktopInput.SetCursorPos(previous.X, previous.Y);
        }
        installedClip = null;
        if (!capture) SetWindowPos(projector, -1, 0, 0, 0, 0, 0x13);
        ignoreFlyout = true;
        capture = manual = Active = false;
    }

    internal static bool ShellProcess(string name) => name is "ShellExperienceHost" or "ShellHost" or
        "StartMenuExperienceHost" or "ShellAppRuntime";

    internal static bool IsFlyout(nint window)
    {
        if (window == 0) return false;
        var type = new StringBuilder(128);
        GetClassName(window, type, type.Capacity);
        if (type.ToString() is "TopLevelWindowForOverflowXamlIsland" or "NotifyIconOverflowWindow") return true;
        GetWindowThreadProcessId(window, out int pid);
        try
        {
            using var process = Process.GetProcessById(pid);
            return ShellProcess(process.ProcessName);
        }
        catch (Exception error) when (error is ArgumentException or InvalidOperationException or System.ComponentModel.Win32Exception)
        {
            return false;
        }
    }

    private void Update(object? sender, EventArgs args)
    {
        if (!available())
        {
            if (mirror != null) { mirror.Dispose(); mirror = null; nextMirror = 0; }
            return;
        }
        if (manual || !GetCursorPos(out Point mouse)) return;
        long now = Environment.TickCount64;
        nint current = GetForegroundWindow();
        if (foreground != current)
        {
            foreground = current;
            flyout = IsFlyout(current);
        }
        bool open = flyout && GetWindowRect(current, out var rect) && output.IntersectsWith(rect.Bounds);
        if (Active)
        {
            if (open || mirror?.Source.Contains(mouse) == true || Control.MouseButtons != MouseButtons.None)
                lastShell = now;
            else if (now - lastShell > 900) Return();
            return;
        }
        if (!open) ignoreFlyout = false;
        if (open && !ignoreFlyout)
        {
            Enter(new Point(output.Right - 80, output.Bottom - 140), false, false);
            return;
        }
        if (!physicalPrimary || now < nextMirror) return;
        nextMirror = now + 2000;
        nint bar = FindWindowEx(0, 0, "Shell_TrayWnd", null);
        nint tray = bar == 0 ? 0 : FindWindowEx(bar, 0, "TrayNotifyWnd", null);
        nint secondary = 0;
        while ((secondary = FindWindowEx(0, secondary, "Shell_SecondaryTrayWnd", null)) != 0)
        {
            if (!GetWindowRect(secondary, out var target) || !center.Contains(target.Bounds) ||
                !GetWindowRect(bar, out var parent) || !GetWindowRect(tray, out var source) ||
                !output.Contains(source.Bounds) || !parent.Bounds.Contains(source.Bounds) ||
                target.Bounds.Height < 10 || source.Bounds.Height < 10 || source.Bounds.Width < 10) continue;
            if (mirror?.Matches(bar, source.Bounds, target.Bounds) == true) return;
            mirror?.Dispose();
            mirror = new TrayMirror(bar, parent.Bounds, source.Bounds, target.Bounds);
            mirror.MouseClick += (_, click) =>
            {
                if (click.Button == MouseButtons.Left && available() && mirror != null && GetCursorPos(out var point) && mirror.Bounds.Contains(point))
                    Enter(Map(point, mirror.Bounds, mirror.Source), false, false);
            };
            if (!mirror.Connect()) { mirror.Dispose(); mirror = null; nextMirror = now + 30000; }
            return;
        }
        mirror?.Dispose();
        mirror = null;
    }

    internal static Point Map(Point point, Rectangle from, Rectangle to) => new(
        to.Left + (point.X - from.Left) * to.Width / from.Width,
        to.Top + (point.Y - from.Top) * to.Height / from.Height);

    private sealed class TrayMirror(nint bar, Rectangle parent, Rectangle source, Rectangle target) : Form
    {
        private nint thumbnail;
        public Rectangle Source => source;
        public bool Matches(nint handle, Rectangle area, Rectangle destination) =>
            bar == handle && source == area && destination == target;
        protected override bool ShowWithoutActivation => true;
        protected override CreateParams CreateParams
        {
            get { var value = base.CreateParams; value.ExStyle |= 0x08000080; return value; }
        }

        public bool Connect()
        {
            FormBorderStyle = FormBorderStyle.None;
            StartPosition = FormStartPosition.Manual;
            ShowInTaskbar = false;
            TopMost = true;
            int width = Math.Min(target.Width, source.Width * target.Height / source.Height);
            Bounds = new Rectangle(target.Right - width, target.Top, width, target.Height);
            if (DwmRegisterThumbnail(Handle, bar, out thumbnail) != 0) return false;
            var crop = source;
            crop.Offset(-parent.Left, -parent.Top);
            var properties = new Thumbnail { Flags = 11, Destination = new(ClientRectangle), Crop = new(crop), Visible = 1 };
            if (DwmUpdateThumbnailProperties(thumbnail, ref properties) != 0) return false;
            Show();
            return true;
        }

        protected override void Dispose(bool disposing)
        {
            if (thumbnail != 0) DwmUnregisterThumbnail(thumbnail);
            thumbnail = 0;
            base.Dispose(disposing);
        }
    }

    public void Dispose()
    {
        timer.Dispose();
        mirror?.Dispose();
        Return();
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct Rect(Rectangle value)
    {
        public int Left = value.Left, Top = value.Top, Right = value.Right, Bottom = value.Bottom;
        public readonly Rectangle Bounds => Rectangle.FromLTRB(Left, Top, Right, Bottom);
    }
    [StructLayout(LayoutKind.Sequential)]
    private struct Thumbnail
    {
        public uint Flags;
        public Rect Destination, Crop;
        public byte Opacity;
        public int Visible, ClientOnly;
    }
    [DllImport("dwmapi.dll")] private static extern int DwmRegisterThumbnail(nint destination, nint source, out nint thumbnail);
    [DllImport("dwmapi.dll")] private static extern int DwmUpdateThumbnailProperties(nint thumbnail, ref Thumbnail properties);
    [DllImport("dwmapi.dll")] private static extern int DwmUnregisterThumbnail(nint thumbnail);
    [DllImport("user32.dll")] private static extern bool GetCursorPos(out Point point);
    [DllImport("user32.dll")] private static extern bool GetWindowRect(nint window, out Rect rect);
    [DllImport("user32.dll")] private static extern nint GetForegroundWindow();
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(nint window, out int process);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetClassName(nint window, StringBuilder text, int count);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern nint FindWindowEx(nint parent, nint after, string name, string? title);
    [DllImport("user32.dll")] private static extern bool SetWindowPos(nint window, nint after, int left, int top, int width, int height, uint flags);
}
