using System.Runtime.InteropServices;
using System.Text;

namespace Vrm;

internal sealed class WorkspacePlacement(Screen output, IReadOnlyList<PaneLayout> panes) : IDisposable
{
    private const uint MoveWithoutActivation = 0x4214;
    private readonly Dictionary<nint, (uint Owner, WindowPlacement Placement)> moved = [];
    private readonly Dictionary<nint, (uint Owner, Screen Screen)> lastPane = [];
    private WinEventCallback? callback;
    private nint showHook, locationHook, foregroundHook, dragEndHook, destroyHook;
    private readonly string? wallpaperTitle = Environment.GetEnvironmentVariable("VRM_WALLPAPER_WINDOW");
    private readonly uint hostPid = uint.TryParse(Environment.GetEnvironmentVariable("VRM_WORKSPACE_HOST_PID"), out uint pid) ? pid : 0;
    private System.Windows.Forms.Timer? fallback;
    private WorkspaceWindowHistory? history;
    private bool disposed;
    private bool frozen;

    public void Start()
    {
        callback = OnWindowEvent;
        const uint skipOwnProcess = 2;
        showHook = SetWinEventHook(0x8002, 0x8002, 0, callback, 0, 0, skipOwnProcess);
        locationHook = SetWinEventHook(0x800B, 0x800B, 0, callback, 0, 0, skipOwnProcess);
        foregroundHook = SetWinEventHook(3, 3, 0, callback, 0, 0, skipOwnProcess);
        dragEndHook = SetWinEventHook(11, 11, 0, callback, 0, 0, skipOwnProcess);
        destroyHook = SetWinEventHook(0x8001, 0x8001, 0, callback, 0, 0, skipOwnProcess);
        if (showHook == 0 || locationHook == 0 || foregroundHook == 0 || dragEndHook == 0)
        {
            fallback = new() { Interval = 500 };
            fallback.Tick += (_, _) => Scan();
            fallback.Start();
        }
        Scan();
        history = WorkspaceWindowHistory.Start(panes, RememberableWindow);
    }

    private void OnWindowEvent(nint hook, uint kind, nint window, int objectId, int childId, uint thread, uint time)
    {
        if (disposed || window == 0 || objectId != 0 || childId != 0) return;
        if (kind == 0x8001)
        {
            lastPane.Remove(window);
            return;
        }
        var root = GetAncestor(window, 2);
        if (root != 0 && (root == window || kind == 0x8002)) PlaceOnPane(root);
    }

    private void Scan() => EnumWindows((window, _) =>
    {
        PlaceOnPane(window);
        return true;
    }, 0);

    private void PlaceOnPane(nint window)
    {
        if (frozen || !IsWindowVisible(window)) return;
        var current = Screen.FromHandle(window);
        if (current.DeviceName != output.DeviceName)
        {
            if (panes.Any(pane => pane.Screen.DeviceName == current.DeviceName) &&
                GetWindowThreadProcessId(window, out uint pid) != 0)
                lastPane[window] = (pid, current);
            return;
        }
        if (!TryGetAppWindow(window, out uint owner, out string title, out int ex)) return;
        const int appWindow = 0x40000;
        if (title.Length == 0 && (ex & appWindow) == 0) return;
        nint parent = GetWindow(window, 4);
        int style = GetWindowLong(window, -16);
        const int caption = 0x00C00000;
        // Owned captioned dialogs belong with their owner. Ignore transient shell popups.
        if (parent != 0 && (style & caption) != caption && (ex & appWindow) == 0) return;
        var target = lastPane.TryGetValue(window, out var last) && last.Owner == owner ? last.Screen : panes[0].Screen;
        if (parent != 0)
        {
            var parentScreen = Screen.FromHandle(parent);
            if (panes.Any(pane => pane.Screen.DeviceName == parentScreen.DeviceName)) target = parentScreen;
        }
        var placement = new WindowPlacement { Length = Marshal.SizeOf<WindowPlacement>() };
        if (!GetWindowPlacement(window, ref placement))
            return;

        // A game can create its borderless window at the virtual monitor's
        // resolution while Windows initially places it on the physical output.
        bool fullscreen = IsBorderlessFullscreen(window, output) ||
            IsNormalPopup(window) && GetWindowRect(window, out var rect) &&
            new Size(rect.Right - rect.Left, rect.Bottom - rect.Top) == target.Bounds.Size;
        Rectangle area = fullscreen ? target.Bounds : target.WorkingArea;
        Rectangle previous = placement.Normal;
        int width = fullscreen ? area.Width : Math.Min(area.Width, previous.Width);
        int height = fullscreen ? area.Height : Math.Min(area.Height, previous.Height);
        if (width < 1 || height < 1)
            return;
        int left = area.X + (area.Width - width) / 2, top = area.Y + (area.Height - height) / 2;
        if (IsIconic(window))
        {
            // Update the restore rectangle without bringing minimized apps to the foreground.
            int x = left - (area.Left - target.Bounds.Left), y = top - (area.Top - target.Bounds.Top);
            if (previous == new Rectangle(x, y, width, height)) return;
            var next = placement;
            next.Bounds = new NativeRect { Left = x, Top = y, Right = x + width, Bottom = y + height };
            next.Max = new Point(-1, -1);
            next.Flags |= 4;
            if (SetWindowPlacement(window, ref next)) moved.TryAdd(window, (owner, placement));
            return;
        }
        bool maximized = IsZoomed(window);
        if (maximized)
            ShowWindowAsync(window, 9);
        if (SetWindowPos(window, 0, left, top,
            width, height, MoveWithoutActivation))
            moved.TryAdd(window, (owner, placement));
        if (maximized) ShowWindowAsync(window, 3);
    }

    private bool TryGetAppWindow(nint window, out uint owner, out string title, out int ex)
    {
        title = "";
        ex = 0;
        uint thread = GetWindowThreadProcessId(window, out owner);
        if (owner == 0 || owner == Environment.ProcessId || owner == hostPid) return false;
        const int toolWindow = 0x80, noActivate = 0x08000000;
        ex = GetWindowLong(window, -20);
        if ((ex & (toolWindow | noActivate)) != 0 || window == GetShellWindow()) return false;
        if (NativeShell.IsFlyout(window) || SnippingControls.IsCaptureSurface(window)) return false;
        if (DwmGetWindowAttribute(window, 14, out int cloaked, sizeof(int)) == 0 && cloaked != 0) return false;
        var gui = new GuiThreadInfo { Size = Marshal.SizeOf<GuiThreadInfo>() };
        if (GetGUIThreadInfo(thread, ref gui) && (gui.Flags & 2) != 0) return false;
        var text = new StringBuilder(512);
        GetWindowText(window, text, text.Capacity);
        title = text.ToString();
        return wallpaperTitle == null || title != wallpaperTitle;
    }

    internal static bool IsBorderlessFullscreen(nint window, Screen screen) =>
        (GetWindowLong(window, -16) & 0x00C00000) == 0 && !IsIconic(window) && !IsZoomed(window) &&
        GetWindowRect(window, out var rect) &&
        Rectangle.FromLTRB(rect.Left, rect.Top, rect.Right, rect.Bottom) == screen.Bounds;

    internal static bool IsNormalPopup(nint window) =>
        (GetWindowLong(window, -16) & unchecked((int)0x80C00000)) == unchecked((int)0x80000000) &&
        !IsIconic(window) && !IsZoomed(window);

    [DllImport("user32.dll")]
    private static extern bool GetWindowRect(nint window, out NativeRect rect);

    private (uint Pid, string Title)? RememberableWindow(nint window)
    {
        if (GetWindow(window, 4) != 0 ||
            !TryGetAppWindow(window, out uint owner, out string title, out _) || title.Length == 0)
            return null;
        return (owner, title);
    }

    internal static void RestoreMovedWindow(nint window, uint owner, WindowPlacement saved, IReadOnlyList<PaneLayout> panes)
    {
        if (GetWindowThreadProcessId(window, out uint currentOwner) == 0 || currentOwner != owner ||
            !panes.Any(pane => pane.Screen.DeviceName == Screen.FromHandle(window).DeviceName))
            return;
        saved.Flags |= 4; // WPF_ASYNCWINDOWPLACEMENT
        bool maximized = IsZoomed(window);
        if (maximized) ShowWindowAsync(window, 9);
        if (SetWindowPlacement(window, ref saved)) return;
        int error = Marshal.GetLastWin32Error();
        if (maximized) ShowWindowAsync(window, 3);
        Console.Error.WriteLine($"Could not restore placement of window 0x{window:X} (PID {owner}, Windows error {error}).");
    }

    internal bool Freeze()
    {
        if (disposed || frozen) return false;
        frozen = true;
        fallback?.Stop();
        history?.Freeze();
        return true;
    }

    internal void ResumeAfterCanceledShutdown()
    {
        if (disposed) return;
        frozen = false;
        history?.ResumeAfterCanceledShutdown();
        fallback?.Start();
    }

    public void Dispose()
    {
        if (disposed) return;
        disposed = true;
        fallback?.Dispose();
        history?.Dispose();
        if (foregroundHook != 0) UnhookWinEvent(foregroundHook);
        if (dragEndHook != 0) UnhookWinEvent(dragEndHook);
        if (destroyHook != 0) UnhookWinEvent(destroyHook);
        if (showHook != 0) UnhookWinEvent(showHook);
        if (locationHook != 0) UnhookWinEvent(locationHook);
        foreach (var (window, (owner, placement)) in moved)
            RestoreMovedWindow(window, owner, placement, panes);
        moved.Clear();
    }

    private delegate void WinEventCallback(nint hook, uint kind, nint window, int objectId, int childId, uint thread, uint time);
    [DllImport("user32.dll")]
    private static extern nint SetWinEventHook(uint first, uint last, nint module, WinEventCallback callback, uint process, uint thread, uint flags);
    [DllImport("user32.dll")]
    private static extern bool UnhookWinEvent(nint hook);
    [DllImport("user32.dll")]
    private static extern nint GetAncestor(nint window, uint flags);
    [DllImport("user32.dll")]
    private static extern nint GetWindow(nint window, uint command);

    internal delegate bool WindowCallback(nint window, nint data);

    [StructLayout(LayoutKind.Sequential)]
    internal struct WindowPlacement
    {
        public int Length, Flags, Show;
        public Point Min, Max;
        public NativeRect Bounds;
        public readonly Rectangle Normal => Rectangle.FromLTRB(Bounds.Left, Bounds.Top, Bounds.Right, Bounds.Bottom);
    }

    [StructLayout(LayoutKind.Sequential)]
    internal struct NativeRect
    {
        public int Left, Top, Right, Bottom;
    }

    [DllImport("user32.dll")]
    internal static extern bool EnumWindows(WindowCallback callback, nint data);
    [DllImport("user32.dll")]
    internal static extern bool IsWindowVisible(nint window);
    [DllImport("user32.dll")]
    private static extern bool IsIconic(nint window);
    [DllImport("user32.dll")]
    private static extern nint GetShellWindow();
    [DllImport("user32.dll", EntryPoint = "GetWindowLongW")]
    private static extern int GetWindowLong(nint window, int index);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern int GetWindowText(nint window, StringBuilder title, int count);
    [DllImport("dwmapi.dll")]
    private static extern int DwmGetWindowAttribute(nint window, int attribute, out int value, int size);
    [StructLayout(LayoutKind.Sequential)]
    private struct GuiThreadInfo
    {
        public int Size, Flags;
        public nint Active, Focus, Capture, MenuOwner, MoveSize, Caret;
        public NativeRect CaretRect;
    }
    [DllImport("user32.dll")]
    private static extern bool GetGUIThreadInfo(uint thread, ref GuiThreadInfo info);
    [DllImport("user32.dll")]
    private static extern uint GetWindowThreadProcessId(nint window, out uint process);
    [DllImport("user32.dll")]
    internal static extern bool GetWindowPlacement(nint window, ref WindowPlacement placement);
    [DllImport("user32.dll", SetLastError = true)]
    internal static extern bool SetWindowPlacement(nint window, ref WindowPlacement placement);
    [DllImport("user32.dll")]
    internal static extern bool SetWindowPos(nint window, nint insertAfter, int x, int y, int width, int height, uint flags);
    [DllImport("user32.dll")]
    internal static extern bool IsZoomed(nint window);
    [DllImport("user32.dll")]
    private static extern bool ShowWindowAsync(nint window, int command);
}
