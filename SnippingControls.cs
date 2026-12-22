using System.Runtime.InteropServices;
using System.Text;

namespace Vrm;

internal sealed class SnippingControls : IDisposable
{
    private const string OverlayClass = "SnipOverlayRootWindow";
    private const uint ShowAboveWithoutActivation = 0x0013; // NOMOVE | NOSIZE | NOACTIVATE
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
        nint overlay = FindWindow(OverlayClass, null);
        bool wasActive = Active;
        Active = overlay != 0 && IsWindowVisible(overlay);
        if (!Active)
        {
            if (wasActive) ended();
            return;
        }
        if (!projecting()) return;

        // Each virtual display has its own native dimmer and selection surface. Keep
        // the physical dimmer behind the projector so those surfaces stay visible.
        GetWindowThreadProcessId(overlay, out uint process);
        bool covered = false;
        EnumWindows((window, _) =>
        {
            if (window == projector) return false;
            GetWindowThreadProcessId(window, out uint owner);
            if (owner != process || window == overlay || !IsWindowVisible(window) ||
                !GetWindowRect(window, out var rect) ||
                Rectangle.FromLTRB(rect.Left, rect.Top, rect.Right, rect.Bottom) != output) return true;
            var name = new StringBuilder(32);
            covered = GetClassName(window, name, name.Capacity) != 0 && name.ToString() == "XamlWindow";
            return !covered;
        }, 0);
        if (covered) SetWindowPos(projector, -1, 0, 0, 0, 0, ShowAboveWithoutActivation);
    }

    public void Dispose() => timer.Dispose();

    private delegate bool WindowCallback(nint window, nint parameter);

    [StructLayout(LayoutKind.Sequential)]
    private struct NativeRect { public int Left, Top, Right, Bottom; }

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern nint FindWindow(string className, string? title);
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
