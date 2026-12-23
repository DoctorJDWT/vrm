using System.ComponentModel;
using System.Runtime.InteropServices;

namespace Vrm;

internal sealed class SplitPointer(Rectangle output, IReadOnlyList<PaneLayout> panes,
    Func<MouseButtons, bool> canRevealWithMouse, Action reveal, Action queueKeyboardReveal) : IDisposable
{
    private const int LowLevelKeyboardHook = 13;
    private const int LowLevelMouseHook = 14;
    private const int MouseMove = 0x0200;
    private HookCallback? callback;
    private nint hook;
    private HookCallback? keyboardCallback;
    private nint keyboardHook;
    private bool revealOnKey;
    private uint? revealKey;
    private Point returnPoint;
    private volatile bool hidden;
    private MouseButtons restorePressed;
    private Point panePointer;
    private Rectangle? previousClip;
    private readonly System.Windows.Forms.Timer recoveryTimer = new() { Interval = 500 };
    private bool editing;
    private SnippingControls? snipping;
    private NativeShell? shell;
    private bool HandedOff => snipping?.Active == true || shell?.Active == true;
    private float[]? presentedPose;
    // The mouse hook builds seam geometry only when a move attempts to leave a pane.
    private PointerProjection? crossingProjection;
    private readonly bool[] manualPositions = ReadManualPositions(panes);
    public bool Hidden => hidden;
    public event Action? SnippingEnded;

    private static bool[] ReadManualPositions(IReadOnlyList<PaneLayout> panes)
    {
        var devices = (Environment.GetEnvironmentVariable("VRM_MANUAL_DESKTOP_POSITIONS") ?? "").Split(',');
        return panes.Select(pane => devices.Contains(pane.Screen.DeviceName, StringComparer.OrdinalIgnoreCase)).ToArray();
    }

    public void PresentPose(float[] pose)
    {
        if (panes.Count >= 2) Volatile.Write(ref presentedPose, pose);
    }

    public bool Hide()
    {
        if (hidden || editing || HandedOff) return false;
        restorePressed = MouseButtons.None;
        panePointer = Cursor.Position;
        previousClip = DesktopInput.ReadPointerClip();
        hidden = true;
        if (UnhookWindowsHookEx(hook))
        {
            hook = 0;
            DesktopInput.SetPointerClip(output);
            var middle = output.Location + output.Size / 2;
            DesktopInput.SetCursorPos(middle.X, middle.Y);
        }
        return true;
    }

    public void Reveal()
    {
        hidden = false;
        if (hook == 0)
        {
            DesktopInput.SetPointerClip(previousClip);
            InstallHook();
        }
        DesktopInput.SetCursorPos(panePointer.X, panePointer.Y);
    }

    public bool SetKeyboardReveal(bool enable)
    {
        if (enable) InstallKeyboardHook();
        revealOnKey = enable && keyboardHook != 0;
        return revealOnKey;
    }

    private void InstallKeyboardHook()
    {
        if (keyboardHook != 0) return;
        keyboardCallback ??= HandleKeyboard;
        keyboardHook = SetWindowsHookEx(LowLevelKeyboardHook, keyboardCallback, GetModuleHandle(null), 0);
    }

    private void RemoveKeyboardHook()
    {
        if (keyboardHook != 0 && UnhookWindowsHookEx(keyboardHook))
            keyboardHook = 0;
    }

    private unsafe nint HandleKeyboard(int code, nint message, nint data)
    {
        if (code >= 0)
        {
            const int keyDown = 0x0100, systemKeyDown = 0x0104;
            const int keyUp = 0x0101, systemKeyUp = 0x0105;
            uint key = *(uint*)data;
            if (revealKey == key)
            {
                // Consume repeats and the release, so the wake key never reaches an app.
                if (message == keyUp || message == systemKeyUp) revealKey = null;
                return 1;
            }
            // The low-level hook runs before Windows updates the asynchronous key state.
            if (revealOnKey && revealKey is null && (message == keyDown || message == systemKeyDown) &&
                (GetAsyncKeyState((int)key) & 0x8000) == 0)
            {
                queueKeyboardReveal();
                if (ForwardWakeKey((Keys)key) || GetAsyncKeyState((int)Keys.LWin) < 0 ||
                    GetAsyncKeyState((int)Keys.RWin) < 0) return CallNextHookEx(0, code, message, data);
                revealKey = key;
                return 1;
            }
        }
        return CallNextHookEx(0, code, message, data);
    }

    internal static bool ForwardWakeKey(Keys key) => key is Keys.LWin or Keys.RWin or Keys.PrintScreen or
        Keys.LShiftKey or Keys.RShiftKey or Keys.LControlKey or Keys.RControlKey or Keys.LMenu or Keys.RMenu;

    public bool SetEditing(bool enable)
    {
        if (enable == editing) return true;
        if (hidden || (enable && HandedOff)) return false;
        if (enable)
        {
            panePointer = Cursor.Position;
            previousClip = DesktopInput.ReadPointerClip();
            if (!UnhookWindowsHookEx(hook)) return false;
            hook = 0;
            editing = true;
            DesktopInput.SetPointerClip(output);
            DesktopInput.SetCursorPos(output.Left + output.Width / 2, output.Top + output.Height / 2);
        }
        else
        {
            DesktopInput.SetPointerClip(previousClip);
            InstallHook();
            editing = false;
            DesktopInput.SetCursorPos(panePointer.X, panePointer.Y);
        }
        return true;
    }

    public void ToggleShell()
    {
        if (!editing && !hidden) shell?.Toggle(snipping?.Active == true);
    }

    public void Start(nint projector, bool physicalPrimary, bool canToggle)
    {
        var source = panes[0].Source;
        returnPoint = Cursor.Position;
        if (!output.Contains(returnPoint))
            returnPoint = output.Location + output.Size / 2;
        var target = source.Location + source.Size / 2;
        DesktopInput.SetCursorPos(target.X, target.Y);
        InstallHook();
        recoveryTimer.Tick += (_, _) => RecoverPointer();
        recoveryTimer.Start();
        shell = new NativeShell(projector, output, source, physicalPrimary, canToggle,
            () => !editing && !hidden && snipping?.Active != true);
        snipping = new SnippingControls(projector, output, () => !editing && !hidden && !shell.Active, () =>
        {
            shell.EndCapture();
            if (editing || hidden) DesktopInput.SetPointerClip(output);
            SnippingEnded?.Invoke();
        });
    }

    public void RecoverPointer(bool forceCenter = false)
    {
        if (hook == 0 || editing || hidden || HandedOff ||
            Control.MouseButtons != MouseButtons.None || !GetCursorPos(out var current)) return;
        if (!forceCenter && !output.Contains(current)) return;
        if (DesktopInput.ReadPointerClip() is not Rectangle clip) return;
        if (RecoveryTarget(panes[0].Source, clip) is Point target &&
            DesktopInput.SetCursorPos(target.X, target.Y))
            Console.WriteLine($"Returned pointer from {current} to {target}.");
    }

    internal static Point? RecoveryTarget(Rectangle center, Rectangle clip)
    {
        var allowed = Rectangle.Intersect(center, clip);
        if (allowed.Width <= 0 || allowed.Height <= 0) return null;
        return allowed.Location + allowed.Size / 2;
    }

    private void InstallHook()
    {
        callback ??= HandleMouse;
        hook = SetWindowsHookEx(LowLevelMouseHook, callback, GetModuleHandle(null), 0);
        if (hook == 0)
        {
            int error = Marshal.GetLastWin32Error();
            DesktopInput.SetCursorPos(returnPoint.X, returnPoint.Y);
            throw new Win32Exception(error, "Windows could not confine the pointer to the virtual displays.");
        }
    }

    private unsafe nint HandleMouse(int code, nint message, nint data)
    {
        if (shell?.Active == true || (snipping?.Active == true && !hidden))
            return CallNextHookEx(0, code, message, data);
        if (code >= 0 && hidden)
        {
            if (message == MouseMove && output.Contains(*(Point*)data))
                return CallNextHookEx(0, code, message, data);
            var button = (int)message switch
            {
                0x0201 or 0x0202 => MouseButtons.Left,
                0x0204 or 0x0205 => MouseButtons.Right,
                0x0207 or 0x0208 => MouseButtons.Middle,
                0x020B or 0x020C => MouseButtons.XButton1,
                _ => MouseButtons.None
            };
            if (button != MouseButtons.None && canRevealWithMouse(button))
            {
                if ((int)message is 0x0201 or 0x0204 or 0x0207 or 0x020B)
                    restorePressed = button;
                else if (restorePressed == button)
                    reveal();
            }
            return 1;
        }
        if (code >= 0 && message == MouseMove)
        {
            Point point = *(Point*)data;
            int destination = PaneAt(point);
            var pose = Volatile.Read(ref presentedPose);
            if (destination < 0 || (pose != null && !manualPositions[destination]))
            {
                // Windows supplies the attempted move even at an unconnected edge.
                Point previous = Cursor.Position;
                int source = destination >= 0 && panes[destination].Source.Contains(previous) ? destination : PaneAt(previous);
                bool automaticCrossing = pose != null && source >= 0 && !manualPositions[source];
                if (source >= 0 && source != destination && (destination < 0 || automaticCrossing))
                {
                    var bounds = panes[source].Source;
                    if (DesktopInput.ReadPointerClip() is Rectangle clip && clip.Contains(previous))
                    {
                        Point? crossing = null;
                        if (automaticCrossing && pose != null)
                        {
                            if (crossingProjection?.Pose != pose)
                                crossingProjection = new PointerProjection(pose, panes.Count);
                            crossing = crossingProjection.FindCrossing(source, previous, point, panes, manualPositions);
                        }
                        var allowed = Rectangle.Intersect(bounds, clip);
                        Point target = crossing is Point landing && clip.Contains(landing)
                            ? landing
                            : new Point(Math.Clamp(point.X, allowed.Left, allowed.Right - 1),
                                Math.Clamp(point.Y, allowed.Top, allowed.Bottom - 1));
                        if (target != previous) DesktopInput.SetCursorPos(target.X, target.Y);
                    }
                    return 1;
                }
            }
        }
        return CallNextHookEx(0, code, message, data);
    }

    private int PaneAt(Point point)
    {
        for (int i = 0; i < panes.Count; i++)
            if (panes[i].Source.Contains(point))
                return i;
        return -1;
    }

    public void Dispose()
    {
        recoveryTimer.Dispose();
        shell?.Dispose();
        revealOnKey = false;
        RemoveKeyboardHook();
        snipping?.Dispose();
        snipping = null;
        if (!hidden && !editing && hook == 0) return;
        if ((hidden || editing) && hook == 0) DesktopInput.SetPointerClip(previousClip);
        if (hook != 0) UnhookWindowsHookEx(hook);
        hook = 0;
        DesktopInput.SetCursorPos(returnPoint.X, returnPoint.Y);
    }

    [DllImport("user32.dll")]
    private static extern bool GetCursorPos(out Point point);

    private delegate nint HookCallback(int code, nint message, nint data);

    [DllImport("user32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern nint SetWindowsHookEx(int id, HookCallback callback, nint module, uint thread);

    [DllImport("user32.dll")]
    private static extern nint CallNextHookEx(nint hook, int code, nint message, nint data);

    [DllImport("user32.dll")]
    private static extern short GetAsyncKeyState(int key);

    [DllImport("user32.dll")]
    private static extern bool UnhookWindowsHookEx(nint hook);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
    private static extern nint GetModuleHandle(string? module);
}
