using System.Runtime.InteropServices;
using System.Text;

namespace Vrm;

internal sealed class SnippingControls : IDisposable
{
    private const string OverlayClass = "SnipOverlayRootWindow";
    private const uint ReorderOnly = 0x4013;
    private uint owner;
    private long lastSurface;
    private readonly nint projector;
    private readonly Rectangle output;
    private readonly Func<bool> projecting;
    private readonly Action ended;
    private readonly System.Windows.Forms.Timer timer = new() { Interval = 100 };
    public SnippingControls(nint projector, Rectangle output, Func<bool> projecting, Action ended)
    {
        this.projector = projector;
        this.output = output;
        this.projecting = projecting;
        this.ended = ended;
        timer.Tick += Update;
        timer.Start();
    }

    public bool Active { get; private set; }

    private void Update(object? sender, EventArgs args)
    {
        nint overlay = 0;
        while ((overlay = FindWindowEx(0, overlay, OverlayClass, null)) != 0 && !Visible(overlay)) { }
        if (overlay == 0 && !Active) return;
        if (overlay != 0) GetWindowThreadProcessId(overlay, out owner);
        bool above = true, toolbar = false;
        nint dimmer = 0, obscuredToolbar = 0;
        EnumWindows((window, _) =>
        {
            if (window == projector) above = false;
            GetWindowThreadProcessId(window, out uint process);
            if (process != owner || !Visible(window) || !GetWindowRect(window, out var rect)) return true;
            var bounds = Rectangle.FromLTRB(rect.Left, rect.Top, rect.Right, rect.Bottom);
            var name = new StringBuilder(128);
            GetClassName(window, name, name.Capacity);
            if (overlay != 0 && above && bounds == output && name.ToString() == "XamlWindow")
                dimmer = window;
            if (IsToolbar(name.ToString(), bounds))
            {
                toolbar = true;
                if (!above && output.Contains(bounds)) obscuredToolbar = window;
            }
            return true;
        }, 0);
        long now = Environment.TickCount64;
        if (overlay != 0 || toolbar) lastSurface = now;
        bool wasActive = Active;
        Active = KeepSession(overlay != 0, toolbar, now - lastSurface);
        if (wasActive != Active)
            Console.WriteLine(Active ? "Native capture started." : "Native capture ended.");
        if (wasActive && !Active) ended();
        if (dimmer != 0 && projecting())
            SetWindowPos(dimmer, projector, 0, 0, 0, 0, ReorderOnly);
        if (obscuredToolbar != 0 && projecting())
            SetWindowPos(obscuredToolbar, -1, 0, 0, 0, 0, ReorderOnly);
    }

    internal static bool KeepSession(bool selection, bool toolbar, long elapsed) =>
        selection || toolbar || elapsed < 1500;

    internal static bool IsToolbar(string name, Rectangle bounds) =>
        (name is "XamlWindow" or "Microsoft.UI.Content.DesktopChildSiteBridge" or "WinUIDesktopWin32WindowClass" ||
            name.Contains("Toolbar", StringComparison.OrdinalIgnoreCase)) &&
        bounds.Height is >= 20 and <= 320 && bounds.Width >= 2 * bounds.Height;

    private static bool Visible(nint window) => IsWindowVisible(window) &&
        (DwmGetWindowAttribute(window, 14, out int cloaked, sizeof(int)) != 0 || cloaked == 0);

    internal static bool IsCaptureSurface(nint window)
    {
        var name = new StringBuilder(128);
        GetClassName(window, name, name.Capacity);
        if (name.ToString() == OverlayClass) return true;
        if (name.ToString() != "XamlWindow" && !name.ToString().Contains("Toolbar", StringComparison.OrdinalIgnoreCase))
            return false;
        GetWindowThreadProcessId(window, out uint owner);
        nint root = 0;
        while ((root = FindWindowEx(0, root, OverlayClass, null)) != 0)
        {
            GetWindowThreadProcessId(root, out uint process);
            if (process == owner) return true;
        }
        return false;
    }

    public void Dispose() => timer.Dispose();

    private delegate bool WindowCallback(nint window, nint parameter);

    [StructLayout(LayoutKind.Sequential)]
    private struct NativeRect { public int Left, Top, Right, Bottom; }

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern nint FindWindowEx(nint parent, nint after, string className, string? title);
    [DllImport("dwmapi.dll")]
    private static extern int DwmGetWindowAttribute(nint window, int attribute, out int value, int size);
    [DllImport("user32.dll")]
    private static extern bool IsWindowVisible(nint window);
    [DllImport("user32.dll")]
    private static extern bool EnumWindows(WindowCallback callback, nint parameter);
    [DllImport("user32.dll")]
    private static extern uint GetWindowThreadProcessId(nint window, out uint process);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern int GetClassName(nint window, StringBuilder name, int capacity);
    [DllImport("user32.dll")]
    private static extern bool GetWindowRect(nint window, out NativeRect rect);
    [DllImport("user32.dll")]
    private static extern bool SetWindowPos(nint window, nint insertAfter, int x, int y, int width, int height, uint flags);
}
