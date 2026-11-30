using Microsoft.Win32;
using System.ComponentModel;
using System.Diagnostics;
using System.Runtime.InteropServices;

namespace Vrm;

internal sealed class Projector : Form
{
    private const int EscapeHotkey = 1;
    private const int PointerHotkey = 2;
    private const int NativePointerHotkey = 3;
    private const string SettingsKey = @"HKEY_CURRENT_USER\Software\VRM";
    private const string ShowFpsSetting = "ShowFps";
    internal const string PerformanceStatusProperty = "VRM.PerformanceStatus";
    private const string FpsVisibleProperty = "VRM.FpsVisible";
    private const string EditingReplyProperty = "VRM.EditingReply";
    private enum CameraVisibility { Off, RevealOnReturn, ManualReveal }
    private enum CameraPresence { Unknown, Present, Away }
    private readonly CancellationTokenSource stop = new();
    private readonly Screen output;
    private readonly IReadOnlyList<PaneLayout> layouts;
    private readonly bool tracked;
    private readonly ProjectedWindows? zones;
    private ZonePicker? picker;
    private ProjectionRenderer? activeRenderer;
    private int performanceSettings =
        (int.TryParse(Environment.GetEnvironmentVariable("VRM_CENTER_FPS_GOAL"), out int goal)
            && goal is >= 30 and <= 360 ? goal : 0)
        | (Environment.GetEnvironmentVariable("VRM_FPS_FOLLOW_ACTIVE") == "1" ? 0x10000 : 0);
    private bool PanesHidden => splitPointer?.Hidden == true || zones?.Hidden == true;
    private readonly int seconds;
    private readonly bool mirrorsOutput;
    private readonly SplitPointer? splitPointer;
    private readonly ProjectedPointer? projectedPointer;
    private readonly WorkspacePlacement? workspacePlacement;
    private WorkspaceTray? tray;
    private EventWaitHandle? settingsRequest;
    private EventWaitHandle? restartRequest;
    private EventWaitHandle? recenterRequest;
    private readonly bool routesPointerWithinOutput;
    private readonly System.Windows.Forms.Timer pointerTimer = new() { Interval = 45 };
    private bool escapeRegistered;
    private bool pointerRegistered;
    private bool nativePointerRegistered;
    private CameraVisibility cameraVisibility;
    private CameraPresence cameraPresence;
    private bool hiddenByCamera;
    private bool suppressCameraHide;
    private volatile string? cameraHideHint;
    private bool rendering;
    private int displayGeneration;
    private volatile bool showFps = true;
    private bool hiddenForPointer;
    private bool gestureInputPaused;
    private (Point Original, Point Source)? pendingPointer;
    private PaneLayout? pressedPane;
    private MouseButtons pressedButton;
    private (Rectangle Source, Point ReturnPoint)? nativePointer;

    public bool Failed { get; private set; }

    public Projector(Screen output, IReadOnlyList<PaneLayout> layouts, int seconds, bool split, bool tracked, ProjectedWindows? zones = null)
    {
        this.tracked = tracked;
        this.zones = zones;
        if (tracked)
            showFps = ReadFpsVisibility();
        this.output = output;
        this.layouts = layouts;
        this.seconds = seconds;
        mirrorsOutput = zones == null && layouts[0].Screen.Equals(output);
        routesPointerWithinOutput = zones == null && !split && (mirrorsOutput || layouts.Count == 3);
        if (zones != null && !layouts[0].Screen.Equals(output))
            projectedPointer = new ProjectedPointer(output.Bounds);
        if (split)
        {
            splitPointer = new SplitPointer(output.Bounds, layouts, CanRevealWithMouse, RevealMonitors,
                () => BeginInvoke(() =>
                {
                    if (!stop.IsCancellationRequested && hiddenByCamera && cameraVisibility == CameraVisibility.ManualReveal)
                        RevealMonitors();
                }));
            if (tracked)
                splitPointer.SnippingEnded += ApplyCameraVisibility;
            workspacePlacement = new WorkspacePlacement(output, layouts);
        }
        Text = mirrorsOutput ? "VRM desktop mirror" : "VRM projector";
        pointerTimer.Tick += (_, _) => RestorePointer();
        StartPosition = FormStartPosition.Manual;
        FormBorderStyle = FormBorderStyle.None;
        ShowInTaskbar = false;
        TopMost = true;
        BackColor = System.Drawing.Color.Black;
        Bounds = output.Bounds;
    }

    protected override bool ShowWithoutActivation => true;
    protected override CreateParams CreateParams
    {
        get
        {
            const int noActivate = 0x08000000;
            var parameters = base.CreateParams;
            // Establish the presentation window's z-order before showing it without activation.
            if (TopMost) parameters.ExStyle |= 0x00000008; // WS_EX_TOPMOST
            if (tracked)
                parameters.ExStyle |= 0x00000080; // WS_EX_TOOLWINDOW
            if (mirrorsOutput || splitPointer is not null || zones != null)
                parameters.ExStyle |= noActivate;
            return parameters;
        }
    }
    protected override void OnPaintBackground(PaintEventArgs e) { }

    protected override void OnShown(EventArgs e)
    {
        base.OnShown(e);
        try
        {
            // Refuse to cover the desktop unless an exit is available from any pane.
            const uint controlAltNoRepeat = 0x4003;
            escapeRegistered = DesktopInput.RegisterHotKey(Handle, EscapeHotkey, controlAltNoRepeat, (uint)Keys.F12);
            if (!escapeRegistered)
                throw new InvalidOperationException("Ctrl+Alt+F12 is already in use. The projector will close.");
            if (splitPointer is null && zones == null)
            {
                pointerRegistered = DesktopInput.RegisterHotKey(Handle, PointerHotkey, controlAltNoRepeat, (uint)Keys.F10);
                if (routesPointerWithinOutput && !mirrorsOutput && pointerRegistered)
                    nativePointerRegistered = DesktopInput.RegisterHotKey(Handle, NativePointerHotkey, controlAltNoRepeat, (uint)Keys.F9);
            }
            if (ClientSize != output.Bounds.Size)
                throw new InvalidOperationException($"Projector client size {ClientSize} differs from output {output.Bounds.Size}.");
            if ((mirrorsOutput || zones != null) && !DesktopInput.SetWindowDisplayAffinity(Handle, 0x11))
                throw new Win32Exception(Marshal.GetLastWin32Error(), "Windows could not exclude the projector from desktop capture.");
            if (splitPointer is not null)
            {
                const int excludedFromPeek = 12;
                int enabled = 1;
                Marshal.ThrowExceptionForHR(DwmSetWindowAttribute(Handle, excludedFromPeek, in enabled, sizeof(int)));
            }

            SystemEvents.DisplaySettingsChanged += DisplayChanged;
            var window = Handle;
            SetWindowProperty(window, FpsVisibleProperty, showFps ? 2 : 1);
            var size = ClientSize;
            var worker = new Thread(() => Render(window, size)) { IsBackground = true, Name = "VRM compositor" };
            worker.SetApartmentState(ApartmentState.MTA);
            rendering = true;
            try
            {
                splitPointer?.Start(Handle);
                projectedPointer?.Start();
                workspacePlacement?.Start();
                if (tracked && Environment.GetEnvironmentVariable("VRM_SETTINGS_EVENT") is string eventName)
                {
                    uint.TryParse(Environment.GetEnvironmentVariable("VRM_WORKSPACE_HOST_PID"), out uint hostPid);
                    settingsRequest = EventWaitHandle.OpenExisting(eventName);
                    if (Environment.GetEnvironmentVariable("VRM_RESTART_EVENT") is string restartEventName)
                        restartRequest = EventWaitHandle.OpenExisting(restartEventName);
                    if (Environment.GetEnvironmentVariable("VRM_RECENTER_EVENT") is string recenterEventName)
                        recenterRequest = EventWaitHandle.OpenExisting(recenterEventName);
                    tray = new WorkspaceTray(() =>
                    {
                        RevealMonitors();
                        // The tray receives the click, but the settings window lives in the host process.
                        if (hostPid != 0)
                            AllowSetForegroundWindow(hostPid);
                        settingsRequest.Set();
                    }, recenter: recenterRequest is { } request ? () => request.Set() : null, toggle: () =>
                    {
                        if (PanesHidden) RevealMonitors();
                        else HideMonitors();
                    }, hidden: () => PanesHidden,
                    toggleFps: ToggleFps, fpsVisible: () => showFps,
                    restart: restartRequest is { } restart ? () => restart.Set() : null,
                    close: Close, canHide: splitPointer is not null || zones != null);
                }
                worker.Start();
            }
            catch { rendering = false; throw; }
            Console.WriteLine("Ctrl+Alt+F12 exits.");
            if (pointerRegistered)
                Console.WriteLine("Ctrl+Alt+F10 returns the pointer to the projected center.");
            if (nativePointerRegistered)
                Console.WriteLine("Ctrl+Alt+F9 gives the pane under the pointer native mouse control.");
        }
        catch (Exception error) { Fail(error.Message); }
    }

    private static bool ReadFpsVisibility()
    {
        try { return Registry.GetValue(SettingsKey, ShowFpsSetting, 1) is not 0; }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or System.Security.SecurityException)
        {
            Console.Error.WriteLine($"Could not read FPS visibility: {error.Message}");
            return true;
        }
    }

    private void ToggleFps() => SetFpsVisibility(!showFps);

    private void SetFpsVisibility(bool visible)
    {
        if (visible == showFps) return;
        try { Registry.SetValue(SettingsKey, ShowFpsSetting, visible ? 1 : 0, RegistryValueKind.DWord); }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or System.Security.SecurityException)
        {
            WorkspaceTheme.ShowError(this, "Could not save FPS visibility", error.Message);
            return;
        }
        showFps = visible;
        SetWindowProperty(Handle, FpsVisibleProperty, visible ? 2 : 1);
    }

    private void Render(nint window, Size size)
    {
        float[]? latestPose = null;
        bool trackerEnded = false;
        if (tracked)
        {
            // A graphics restart must leave the existing pose pipe reader in place.
            _ = Task.Run(() =>
            {
                using var input = Console.OpenStandardInput();
                int values = layouts.Count * PaneScaler.PoseValuesPerPane;
                try
                {
                    while (!stop.IsCancellationRequested)
                    {
                        var pose = new float[values];
                        input.ReadExactly(MemoryMarshal.AsBytes(pose.AsSpan()));
                        Volatile.Write(ref latestPose, pose);
                        Volatile.Read(ref activeRenderer)?.Signal();
                    }
                }
                catch (IOException) { }
                finally
                {
                    Volatile.Write(ref trackerEnded, true);
                    Volatile.Read(ref activeRenderer)?.Signal();
                }
            });
        }

        string? error = null;
        bool hasPresented = false;
        long? recoveryStarted = null;
        while (!stop.IsCancellationRequested)
        {
            int generation = Volatile.Read(ref displayGeneration);
            try
            {
                var current = Screen.AllScreens.ToDictionary(screen => screen.DeviceName, screen => screen.Bounds);
                bool SameBounds(Screen screen) =>
                    current.TryGetValue(screen.DeviceName, out var bounds) && screen.Bounds == bounds;
                if (!SameBounds(output) || layouts.Any(layout => !SameBounds(layout.Screen)))
                    throw new DisplayUnavailableException("A projector or capture display moved, resized, or disappeared.");

                int.TryParse(Environment.GetEnvironmentVariable("VRM_WORKSPACE_HOST_PID"), out int hostPid);
                using var renderer = new ProjectionRenderer(zones, () => Volatile.Read(ref performanceSettings), hostPid);
                Volatile.Write(ref activeRenderer, renderer);
                renderer.Run(window, size, output.DeviceName, layouts, seconds, stop.Token, tracked, splitPointer,
                    () => showFps, () => cameraHideHint, () => Volatile.Read(ref latestPose),
                    () => Volatile.Read(ref trackerEnded), () => generation != Volatile.Read(ref displayGeneration),
                    () =>
                    {
                        hasPresented = true;
                        if (recoveryStarted is null)
                            return;
                        recoveryStarted = null;
                        Console.WriteLine("Projection recovered after a display change.");
                    });
                break;
            }
            catch (Exception failure)
            {
                if (stop.IsCancellationRequested)
                    break;
                bool canRetryInvalidState = hasPresented || recoveryStarted.HasValue ||
                    generation != Volatile.Read(ref displayGeneration);
                if (!ProjectionRenderer.CanRecover(failure, canRetryInvalidState))
                {
                    error = failure.ToString();
                    break;
                }
                recoveryStarted ??= Stopwatch.GetTimestamp();
                if (Stopwatch.GetElapsedTime(recoveryStarted.Value) >= TimeSpan.FromSeconds(8))
                {
                    error = $"Projection could not recover after a display change. {failure}";
                    break;
                }
                Console.Error.WriteLine($"Reconnecting projection: {failure.Message} (0x{failure.HResult:X8})");
                if (stop.Token.WaitHandle.WaitOne(350))
                    break;
            }
            finally { Volatile.Write(ref activeRenderer, null); }
        }

        BeginInvoke(() =>
        {
            rendering = false;
            if (error is null || stop.IsCancellationRequested)
                Close();
            else
                Fail(error);
        });
    }

    private void DisplayChanged(object? sender, EventArgs e) => Interlocked.Increment(ref displayGeneration);

    protected override void OnMouseDown(MouseEventArgs e)
    {
        if (zones != null)
        {
            if (PanesHidden) { RevealMonitors(); return; }
            if (e.Button == MouseButtons.Right && zones.Hit(e.Location,ClientSize).Zone < 0) settingsRequest?.Set();
            else zones.Down(this,e);
            return;
        }
        if (splitPointer is null && (e.Button == MouseButtons.Left || (routesPointerWithinOutput && e.Button == MouseButtons.Right)))
        {
            pressedButton = e.Button;
            pressedPane = layouts.FirstOrDefault(pane => pane.Destination.Contains(e.Location));
        }
    }

    protected override void OnMouseUp(MouseEventArgs e)
    {
        if (zones != null)
        {
            if (zones.Up(this, e)) activeRenderer?.Signal();
            return;
        }
        if (splitPointer?.Hidden == true && CanRevealWithMouse(e.Button))
        {
            RevealMonitors();
            return;
        }
        var pane = pressedPane;
        pressedPane = null;
        if (e.Button != pressedButton || pane is null || !pane.Destination.Contains(e.Location))
            return;
        RoutePointer(pane, e.Location, e.Button, 0);
    }

    protected override void OnMouseWheel(MouseEventArgs e)
    {
        if (!routesPointerWithinOutput)
            return;
        var pane = layouts.FirstOrDefault(pane => pane.Destination.Contains(e.Location));
        if (pane is not null)
        {
            if (e is HandledMouseEventArgs args)
                args.Handled = true;
            RoutePointer(pane, e.Location, MouseButtons.None, e.Delta);
        }
    }

    protected override void OnMouseMove(MouseEventArgs e)
    {
        if (zones?.Motion(this, e) == true) activeRenderer?.Signal();
        base.OnMouseMove(e);
    }

    protected override void OnMouseCaptureChanged(EventArgs e)
    {
        if (!Capture && zones?.CancelMouseInput() == true) activeRenderer?.Signal();
        base.OnMouseCaptureChanged(e);
    }

    private void RoutePointer(PaneLayout pane, Point location, MouseButtons button, int scroll)
    {
        Point target = pane.SourcePoint(location);
        Point? returnTo = null;
        if (routesPointerWithinOutput)
        {
            RestorePointer();
            Capture = false;
            if (!mirrorsOutput)
                returnTo = PointToScreen(location);
            else
            {
                if (pane.Screen.Equals(output))
                {
                    // Give the real desktop the hit-test when the source is behind this window.
                    DesktopInput.ShowWindow(Handle, 0);
                    hiddenForPointer = true;
                }
                pendingPointer = (PointToScreen(location), target);
                pointerTimer.Start();
            }
        }

        bool sent = scroll != 0 ? DesktopInput.Scroll(target, scroll, returnTo) : DesktopInput.Click(target, button, returnTo);
        if (!sent)
        {
            Console.Error.WriteLine("Could not route the click. The source app may be blocking pointer movement or synthetic input.");
            RestorePointer();
        }
    }

    private void RestorePointer(bool reopen = true)
    {
        pointerTimer.Stop();
        if (pendingPointer is { } positions && Cursor.Position == positions.Source)
            DesktopInput.SetCursorPos(positions.Original.X, positions.Original.Y);
        pendingPointer = null;
        if (hiddenForPointer)
        {
            hiddenForPointer = false;
            if (reopen)
                DesktopInput.ShowWindow(Handle, 4);
        }
    }

    private void EnterNativePointer()
    {
        Point original = Cursor.Position;
        Point local = PointToClient(original);
        var pane = layouts.FirstOrDefault(pane => pane.Destination.Contains(local));
        if (pane is null)
            return;

        var desktop = SystemInformation.VirtualScreen;
        if (DesktopInput.ReadPointerClip() != desktop)
        {
            Console.Error.WriteLine("Windows has already confined the mouse. Release it in the active app first.");
            return;
        }

        RestorePointer();
        Capture = false;
        if (!DesktopInput.SetPointerClip(pane.Source))
        {
            Console.Error.WriteLine("Windows could not give the virtual display mouse control.");
            return;
        }
        nativePointer = (pane.Source, original);
        var target = pane.SourcePoint(local);
        if (!DesktopInput.SetCursorPos(target.X, target.Y))
            LeaveNativePointer();
    }

    private void LeaveNativePointer()
    {
        if (nativePointer is not { } current)
            return;
        nativePointer = null;
        if (DesktopInput.ReadPointerClip() is Rectangle clip && current.Source.Contains(clip))
            DesktopInput.SetPointerClip(null);
        DesktopInput.SetCursorPos(current.ReturnPoint.X, current.ReturnPoint.Y);
    }

    private bool CanRevealWithMouse(MouseButtons button) => hiddenByCamera
        ? cameraVisibility == CameraVisibility.ManualReveal && button != MouseButtons.None
        : button == MouseButtons.Left;

    private void HideMonitors()
    {
        if (zones != null) { zones.Hidden = true; zones.CancelMouseInput(); zones.Gestures.Reset(); activeRenderer?.Signal(); }
        splitPointer?.Hide();
        hiddenByCamera = false;
        UpdateRevealInput();
    }

    private void RevealMonitors()
    {
        if (!PanesHidden)
            return;
        if (zones != null) { zones.Hidden = false; activeRenderer?.Signal(); }
        splitPointer?.Reveal();
        hiddenByCamera = false;
        UpdateRevealInput();
        suppressCameraHide = cameraVisibility != CameraVisibility.Off && cameraPresence != CameraPresence.Present;
    }

    private void ApplyCameraVisibility()
    {
        if ((splitPointer is null && zones == null) || stop.IsCancellationRequested)
            return;
        if (cameraVisibility == CameraVisibility.Off || cameraPresence == CameraPresence.Present)
            suppressCameraHide = false;
        if (hiddenByCamera && (cameraVisibility == CameraVisibility.Off ||
            (cameraVisibility == CameraVisibility.RevealOnReturn && cameraPresence == CameraPresence.Present)))
        {
            splitPointer?.Reveal();
            if (zones != null) { zones.Hidden = false; activeRenderer?.Signal(); }
            hiddenByCamera = false;
        }
        else if (cameraVisibility != CameraVisibility.Off && cameraPresence == CameraPresence.Away && !suppressCameraHide && !PanesHidden)
        {
            hiddenByCamera = splitPointer?.Hide() == true;
            if (zones != null) { zones.Hidden = hiddenByCamera = true; zones.CancelMouseInput(); zones.Gestures.Reset(); activeRenderer?.Signal(); }
        }
        UpdateRevealInput();
    }

    private void UpdateRevealInput()
    {
        bool keyEnabled = splitPointer?.SetKeyboardReveal(hiddenByCamera &&
            cameraVisibility == CameraVisibility.ManualReveal) == true;
        cameraHideHint = !hiddenByCamera ? null
            : cameraVisibility == CameraVisibility.RevealOnReturn ? "Show your face to reveal the monitors."
            : keyEnabled ? "Press any key or click to reveal the monitors."
            : "Click to reveal the monitors.";
    }

    protected override void WndProc(ref Message message)
    {
        if (message.Msg is 0x8070 or 0x8074 && tracked && zones == null)
        {
            int fps = (int)message.WParam;
            if (fps == 0 || fps is >= 30 and <= 360)
            {
                int follow = message.Msg == 0x8074
                    ? (message.LParam == 0 ? 0 : 0x10000) : performanceSettings & 0x10000;
                Volatile.Write(ref performanceSettings, fps | follow);
                Volatile.Read(ref activeRenderer)?.Signal();
                message.Result = 1;
            }
            return;
        }
        if (message.Msg == 0x8071 && tracked && zones == null)
        {
            bool follow = message.WParam != 0;
            Volatile.Write(ref performanceSettings, (performanceSettings & 0xffff) | (follow ? 0x10000 : 0));
            Volatile.Read(ref activeRenderer)?.Signal();
            return;
        }
        if (message.Msg == 0x8075 && tracked && zones == null)
        {
            message.Result = Volatile.Read(ref activeRenderer)?.PerformanceStatus ?? 0;
            return;
        }
        if (message.Msg == 0x8076 && tracked)
        {
            if (message.WParam == 1) ToggleFps();
            else if (message.WParam is 2 or 3) SetFpsVisibility(message.WParam == 3);
            message.Result = showFps ? 1 : 0;
            return;
        }
        if (zones != null)
        {
            if (message.Msg is 0x020a or 0x020e)
            {
                if (DesktopInput.GetMessageExtraInfo() == DesktopInput.ProjectedWheelTag) return;
                int packed = (int)message.LParam;
                var screen = new Point((short)packed, (short)(packed >> 16));
                zones.Wheel(this, PointToClient(screen), message.Msg, message.WParam);
                return;
            }
            if (message.Msg == WindowGestures.SampleMessage)
            {
                var size = ClientSize;
                int packed = (int)message.LParam;
                var point = new Point((packed & 0x7fff) * (size.Width - 1) / 32767,
                                      ((packed >> 16) & 0x7fff) * (size.Height - 1) / 32767);
                var pose = (HandPose)(int)message.WParam;
                bool changed = gestureInputPaused || picker is { Visible: true } || size.Width <= 0 || size.Height <= 0
                    ? zones.Gestures.Reset()
                    : zones.Gestures.Update(pose, point, size, zones, System.Diagnostics.Stopwatch.GetTimestamp());
                if (changed) activeRenderer?.Signal();
                return;
            }
            if (message.Msg == 0x806a && (uint)(int)message.WParam < layouts.Count)
            {
                int slot = (int)message.WParam;
                if (slot == zones.MainZone) return;
                zones.Gestures.Reset();
                picker?.Close();
                string[] roles = (Environment.GetEnvironmentVariable("VRM_ACTIVE_ROLES") ?? "").Split(',');
                string role = slot < roles.Length && roles[slot].Length > 0 ? roles[slot] : $"Zone {slot + 1}";
                picker = new ZonePicker(output.Bounds, role, layouts[0].Screen.Equals(output), hwnd => zones.Chosen(slot, hwnd));
                picker.Show(this);
                picker.Activate();
                var opened = picker;
                if (!SystemInformation.HighContrast && !WorkspaceTheme.SolidDark)
                    zones.RequestBackdrop(bitmap =>
                    {
                        if (IsDisposed || Disposing) { bitmap.Dispose(); return; }
                        BeginInvoke(() => opened.SetBackdrop(bitmap));
                    });
                activeRenderer?.Signal();
                return;
            }
            if (message.Msg == 0x8068)
            {
                if ((uint)(int)message.WParam < layouts.Count) zones.MainZone = (int)message.WParam;
                activeRenderer?.Signal();
                return;
            }
            if (message.Msg == 0x8069) { message.Result = zones.MainZone; return; }
            if (message.Msg == 0x8067) { TopMost = message.WParam != 0; return; }
            if (message.Msg == 0x8064)
            {
                int index = (int)message.WParam;
                message.Result = (uint)index < layouts.Count ? zones.Source(index) : 0;
                return;
            }
            if (message.Msg == 0x8065) { message.Result = zones.Midpoint((int)message.WParam,ClientSize); return; }
            if (message.Msg == ProjectedWindows.Bind)
            {
                zones.Assign((int)message.WParam,message.LParam);
                activeRenderer?.Signal();
                message.Result = 1;
                return;
            }
            if (message.Msg == ProjectedWindows.HitTest)
            {
                message.Result = zones.Hit(PointToClient(new Point((int)message.WParam,(int)message.LParam)),ClientSize).Zone + 1;
                return;
            }
            if (message.Msg == 0x8052)
            {
                gestureInputPaused = message.WParam != 0;
                if (zones.Gestures.Reset()) activeRenderer?.Signal();
                message.Result = 1;
                ReplyToEditingRequest(message);
                return;
            }
        }
        if (message.Msg == 0x8052 && tracked && splitPointer != null)
        {
            bool enable = message.WParam != 0;
            bool accepted = splitPointer.SetEditing(enable);
            if (accepted && !enable)
                ApplyCameraVisibility();
            message.Result = accepted ? 1 : 0;
            ReplyToEditingRequest(message);
            return;
        }
        if (message.Msg == 0x8051 && tracked && (splitPointer != null || zones != null))
        {
            HideMonitors();
            return;
        }
        if (message.Msg == 0x8053 && tracked && (splitPointer != null || zones != null))
        {
            cameraVisibility = (CameraVisibility)(int)message.WParam;
            cameraPresence = (CameraPresence)(int)message.LParam;
            ApplyCameraVisibility();
            return;
        }
        if (message.Msg == 0x0312)
        {
            if (message.WParam == EscapeHotkey)
                Close();
            if (message.WParam == PointerHotkey)
            {
                if (nativePointer.HasValue)
                {
                    LeaveNativePointer();
                    return;
                }
                RestorePointer();
                var center = layouts[0].Destination;
                DesktopInput.SetCursorPos(output.Bounds.X + center.X + center.Width / 2, output.Bounds.Y + center.Y + center.Height / 2);
            }
            if (message.WParam == NativePointerHotkey)
            {
                if (nativePointer.HasValue)
                    LeaveNativePointer();
                else
                    EnterNativePointer();
            }
            return;
        }
        base.WndProc(ref message);
    }

    private void Fail(string message)
    {
        Failed = true;
        Console.Error.WriteLine(message);
        Close();
    }

    private void ReplyToEditingRequest(Message message)
    {
        if (message.LParam != 0)
            SetWindowProperty(Handle, EditingReplyProperty, message.LParam * 2 + message.Result);
    }

    [DllImport("user32.dll", EntryPoint = "SetPropW", CharSet = CharSet.Unicode)]
    internal static extern bool SetWindowProperty(nint window, string name, nint value);

    [DllImport("user32.dll", EntryPoint = "RemovePropW", CharSet = CharSet.Unicode)]
    private static extern nint RemoveWindowProperty(nint window, string name);

    [DllImport("dwmapi.dll")]
    private static extern int DwmSetWindowAttribute(nint window, int attribute, in int value, int size);

    [DllImport("user32.dll")]
    private static extern bool AllowSetForegroundWindow(uint processId);

    protected override void OnFormClosed(FormClosedEventArgs e)
    {
        RemoveWindowProperty(Handle, EditingReplyProperty);
        RemoveWindowProperty(Handle, FpsVisibleProperty);
        RemoveWindowProperty(Handle, PerformanceStatusProperty);
        tray?.Dispose();
        settingsRequest?.Dispose();
        restartRequest?.Dispose();
        recenterRequest?.Dispose();
        SystemEvents.DisplaySettingsChanged -= DisplayChanged;
        if (escapeRegistered)
            DesktopInput.UnregisterHotKey(Handle, EscapeHotkey);
        if (pointerRegistered)
            DesktopInput.UnregisterHotKey(Handle, PointerHotkey);
        if (nativePointerRegistered)
            DesktopInput.UnregisterHotKey(Handle, NativePointerHotkey);
        base.OnFormClosed(e);
    }

    protected override void OnFormClosing(FormClosingEventArgs e)
    {
        workspacePlacement?.Dispose();
        splitPointer?.Dispose();
        projectedPointer?.Dispose();
        LeaveNativePointer();
        RestorePointer(reopen: false);
        if (rendering)
        {
            e.Cancel = true;
            stop.Cancel();
            Hide();
        }
        base.OnFormClosing(e);
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            projectedPointer?.Dispose();
            pointerTimer.Dispose();
            stop.Dispose();
        }
        base.Dispose(disposing);
    }
}
