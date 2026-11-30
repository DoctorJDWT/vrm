using System.ComponentModel;
using System.Runtime.InteropServices;
using Vrm;
using static Vrm.WorkspacePlacement;

internal static class PlacementChecks
{
    public static void Run()
    {
        nint desktop = CreateDesktop($"VRM-Placement-{Guid.NewGuid():N}", 0, 0, 0, 0x10000000, 0);
        if (desktop == 0) throw new Win32Exception(Marshal.GetLastWin32Error());
        Exception failure = null;
        var thread = new Thread(() =>
        {
            try
            {
                if (!SetThreadDesktop(desktop)) throw new Win32Exception(Marshal.GetLastWin32Error());
                CheckWindow();
                CheckHeldButtons();
            }
            catch (Exception error) { failure = error; }
        });
        thread.SetApartmentState(ApartmentState.STA);
        try
        {
            thread.Start();
            thread.Join();
        }
        finally { CloseDesktop(desktop); }
        if (failure != null) throw new InvalidOperationException("Private desktop placement check failed", failure);
        Console.WriteLine("Private-desktop restore, owner guard, rejected placement, cross-pane drag and canceled presses passed.");
    }

    private static void CheckHeldButtons()
    {
        using var source = new CaptionWindow { Bounds = new Rectangle(20, 20, 460, 300) };
        using var host = new HostWindow();
        using var projector = new Form { ClientSize = new Size(600, 300) };
        source.Show();
        string previousHost = Environment.GetEnvironmentVariable("VRM_ZONE_HOST");
        Environment.SetEnvironmentVariable("VRM_ZONE_HOST", host.Handle.ToString());
        ProjectedWindows zones;
        try { zones = new ProjectedWindows(3, projector.ClientRectangle, false); }
        finally { Environment.SetEnvironmentVariable("VRM_ZONE_HOST", previousHost); }
        var pose = new float[3 * PaneScaler.PoseValuesPerPane];
        for (int i = 0; i < 3; i++) PointerChecks.SetPane(pose, i, -1 + 2f*i/3, -1 + 2f*(i+1)/3, 1, 1);
        zones.Present(pose, pose);
        zones.Assign(1, source.Handle);
        var press = new MouseEventArgs(MouseButtons.Left, 1, 300, 150, 0);
        var destination = new MouseEventArgs(MouseButtons.Left, 1, 500, 150, 0);
        var otherButton = new MouseEventArgs(MouseButtons.Right, 1, 500, 150, 0);
        zones.Down(projector, press);
        zones.Motion(projector, destination);
        zones.Up(projector, otherButton);
        if (zones.Preview?.Window != source.Handle)
            throw new InvalidOperationException("Releasing the other button canceled a cross-pane drag");
        zones.Up(projector, destination);
        Application.DoEvents();
        if (!host.Requests.SequenceEqual([(ProjectedWindows.Move, 2, source.Handle)]))
            throw new InvalidOperationException("Cross-pane release failed to request exactly one move");
        zones.Down(projector, press);
        zones.Assign(1, 0);
        zones.Up(projector, press);
        Application.DoEvents();
        if (host.Requests.Count != 1)
            throw new InvalidOperationException("A held click was delivered to a different pane assignment");
        zones.Assign(1, source.Handle);
        zones.Down(projector, press);
        zones.Motion(projector, destination);
        zones.MainZone = 1;
        if (zones.Preview != null || zones.Up(projector, destination))
            throw new InvalidOperationException("Promoting the grabbed zone to desktop preserved stale input");
    }

    private sealed class CaptionWindow : Form
    {
        protected override void WndProc(ref Message message)
        {
            if (message.Msg == 0x84) message.Result = 2; // WM_NCHITTEST, HTCAPTION
            else base.WndProc(ref message);
        }
    }

    private sealed class HostWindow : NativeWindow, IDisposable
    {
        public List<(int Message, int Zone, nint Window)> Requests { get; } = [];
        public HostWindow() => CreateHandle(new CreateParams { Parent = -3 });
        protected override void WndProc(ref Message message)
        {
            if (message.Msg is ProjectedWindows.Move or ProjectedWindows.Pick)
                Requests.Add((message.Msg, (int)message.WParam, message.LParam));
            else base.WndProc(ref message);
        }
        public void Dispose() => DestroyHandle();
    }

    private static WindowPlacement Read(nint hwnd)
    {
        var placement = new WindowPlacement { Length = Marshal.SizeOf<WindowPlacement>() };
        if (!GetWindowPlacement(hwnd, ref placement)) throw new InvalidOperationException("Could not read test window placement");
        return placement;
    }

    private static void CheckWindow()
    {
        using var form = new Form { StartPosition = FormStartPosition.Manual, Bounds = new Rectangle(30, 60, 460, 320) };
        form.Show();
        Application.DoEvents();
        nint hwnd = form.Handle;
        uint owner = (uint)Environment.ProcessId;
        var screen = Screen.FromHandle(hwnd);
        var panes = new[] { new PaneLayout(screen, screen.Bounds, screen.Bounds) };
        var saved = Read(hwnd);
        form.Bounds = new Rectangle(90, 130, 540, 400);
        var moved = Read(hwnd);
        RestoreMovedWindow(hwnd, owner + 1, saved, panes);
        if (Read(hwnd).Normal != moved.Normal)
            throw new InvalidOperationException("A reassigned window was restored across the owner boundary");

        form.WindowState = FormWindowState.Maximized;
        Application.DoEvents();
        if (!IsZoomed(hwnd)) throw new InvalidOperationException("Test window did not maximize");
        var invalid = saved;
        invalid.Length = 0;
        var stderr = Console.Error;
        using var log = new StringWriter();
        try
        {
            Console.SetError(log);
            RestoreMovedWindow(hwnd, owner, invalid, panes);
        }
        finally { Console.SetError(stderr); }
        Application.DoEvents();
        if (!log.ToString().Contains($"PID {owner}, Windows error") || !IsZoomed(hwnd) || Read(hwnd).Normal != moved.Normal)
            throw new InvalidOperationException("Rejected restore did not preserve placement and report the affected window");
        RestoreMovedWindow(hwnd, owner, saved, panes);
        Application.DoEvents();
        var actual = Read(hwnd);
        if (actual.Normal != saved.Normal || actual.Show != saved.Show)
            throw new InvalidOperationException($"Restore returned {actual.Normal}, expected {saved.Normal}");
    }

    [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern nint CreateDesktop(string name, nint device, nint mode, int flags, uint access, nint attributes);
    [DllImport("user32.dll", SetLastError = true)] private static extern bool SetThreadDesktop(nint desktop);
    [DllImport("user32.dll")] private static extern bool CloseDesktop(nint desktop);
}
