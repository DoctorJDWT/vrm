using System.ComponentModel;
using System.Diagnostics;
using System.Text.Json;
using System.Runtime.InteropServices;
using Vrm;
using static Vrm.WorkspacePlacement;

internal static class PlacementChecks
{
    public static void Run()
    {
        CheckPlacementSafety();
        nint desktop = CreateDesktop($"VRM-Placement-{Guid.NewGuid():N}", 0, 0, 0, 0x10000000, 0);
        if (desktop == 0) throw new Win32Exception(Marshal.GetLastWin32Error());
        Exception failure = null;
        var thread = new Thread(() =>
        {
            try
            {
                if (!SetThreadDesktop(desktop)) throw new Win32Exception(Marshal.GetLastWin32Error());
                CheckWindow();
                CheckFullscreenRestore();
                CheckFullscreenMonitorChoice();
                CheckPlacementSave();
                CheckStaleHistory();
                CheckMinimizedHistory();
                CheckFrozenPlacement();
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

    private static void CheckPlacementSafety()
    {
        var primary = new Rectangle(0, 0, 1920, 1032);
        var right = new Rectangle(3840, -989, 1080, 1920);
        var farRight = new Rectangle(4920, -989, 1080, 1920);
        var stale = new Rectangle(4582, -1454, 512, 601);
        if (!right.IntersectsWith(stale) || !farRight.IntersectsWith(stale) ||
            new[] { primary, right, farRight }.Any(area => PlacementSafety.Accessible(stale, area)) ||
            PlacementSafety.Center(stale, primary) != new Rectangle(704, 215, 512, 601))
            throw new InvalidOperationException("An unreachable title bar was mistaken for a usable window.");
        if (!PlacementSafety.Accessible(new(478, 0, 480, 600), new(Point.Empty, farRight.Size)) ||
            !PlacementSafety.Accessible(new(5398, -989, 480, 600), farRight) ||
            !PlacementSafety.Accessible(new(-1910, -900, 640, 480), new(-1920, -960, 1920, 1080)) ||
            !PlacementSafety.Accessible(new(-8, -8, 1936, 1048), primary) ||
            PlacementSafety.Accessible(new(int.MaxValue - 1, 0, 640, 480), primary))
            throw new InvalidOperationException("Placement validation lost valid negative coordinates or overflowed.");

        var safety = new PlacementSafety();
        for (int tick = 0; tick < 1500; tick++) safety.Queue(1, 10, tick);
        if (safety.TryMove(1, 10, 599) || safety.Drain(1499).Length != 0 ||
            safety.Drain(1500).Length != 1 || safety.Drain(1500).Length != 0)
            throw new InvalidOperationException("Startup events were not coalesced with a bounded delay.");
        int attempts = 0;
        for (int tick = 1500; tick < 20000; tick++)
        {
            if (safety.TryMove(1, 10, tick)) attempts++;
            if (safety.TryMove(1, 10, tick)) throw new InvalidOperationException("Duplicate move admitted.");
        }
        if (attempts != 4) throw new InvalidOperationException($"Storm admitted {attempts} moves.");
        safety.Queue(1, 10, 20000, dragEnd: true);
        if (!safety.KeepCurrent(1, 10) || !safety.TryMove(1, 10, 20100) ||
            safety.Ready(1, 11, 20101) || safety.KeepCurrent(1, 11))
            throw new InvalidOperationException("Drag intent or handle reuse was ignored.");
        safety.Forget(1);
        if (safety.Ready(1, 11, 22000) || !safety.TryMove(1, 11, 22600, recovery: true) ||
            !safety.KeepCurrent(1, 11)) throw new InvalidOperationException("History could undo recovery.");
        Console.WriteLine("Placement geometry, startup coalescing, shared retry budget and drag guards passed.");
    }

    private static void CheckStaleHistory()
    {
        var folder = Directory.CreateTempSubdirectory("VRM-stale-check-");
        try
        {
            string path = Path.Combine(folder.FullName, "history.json");
            var screen = Screen.PrimaryScreen!;
            using var form = new Form { StartPosition = FormStartPosition.Manual,
                Bounds = new Rectangle(screen.WorkingArea.Location, new Size(460, 320)) };
            form.Show();
            nint handle = form.Handle;
            WorkspaceWindowHistory OpenHistory() => new(new() { ["Center"] = screen },
                hwnd => hwnd == handle ? ((uint)Environment.ProcessId, "Stale probe") : null, path, File.Create);
            using (var history = OpenHistory()) PumpUntil(() => File.Exists(path));
            var snapshot = System.Text.Json.Nodes.JsonNode.Parse(File.ReadAllText(path));
            snapshot[0]["Y"] = -1454;
            snapshot[0]["Maximized"] = true;
            File.WriteAllText(path, snapshot.ToJsonString());
            var expected = Read(handle).Normal;
            using var restored = OpenHistory();
            PumpUntil(() => !File.ReadAllText(path).Contains("-1454"));
            if (Read(handle).Normal != expected || IsZoomed(handle))
                throw new InvalidOperationException("Stale history overrode an accessible window.");
        }
        finally { folder.Delete(recursive: true); }
    }

    private static void CheckMinimizedHistory()
    {
        var folder = Directory.CreateTempSubdirectory("VRM-minimized-check-");
        try
        {
            string path = Path.Combine(folder.FullName, "history.json");
            var screen = Screen.PrimaryScreen!;
            using var form = new Form { StartPosition = FormStartPosition.Manual,
                Bounds = new Rectangle(screen.WorkingArea.X + 50, screen.WorkingArea.Y + 40, 460, 320) };
            form.Show();
            nint handle = form.Handle;
            WorkspaceWindowHistory OpenHistory() => new(new() { ["Center"] = screen },
                hwnd => hwnd == handle ? ((uint)Environment.ProcessId, "Minimized probe") : null, path, File.Create);
            var expected = Read(handle).Normal;
            form.WindowState = FormWindowState.Maximized;
            using (var history = OpenHistory()) PumpUntil(() => File.Exists(path));
            form.WindowState = FormWindowState.Normal;
            form.Bounds = new Rectangle(screen.WorkingArea.Location, new Size(320, 240));
            form.WindowState = FormWindowState.Minimized;
            using var restored = OpenHistory();
            PumpUntil(() => Read(handle).Normal == expected);
            if (form.WindowState != FormWindowState.Minimized || (Read(handle).Flags & 2) == 0)
                throw new InvalidOperationException("Minimized restore lost its maximized state or activated the window.");
        }
        finally { folder.Delete(recursive: true); }
    }

    private static void CheckPlacementSave()
    {
        var folder = Directory.CreateTempSubdirectory("VRM-placement-check-");
        string path = Path.Combine(folder.FullName, "history.json");
        using var writing = new ManualResetEventSlim();
        using var release = new ManualResetEventSlim();
        using var form = new Form { StartPosition = FormStartPosition.Manual, Bounds = new Rectangle(20, 20, 320, 240) };
        form.Show();
        nint handle = form.Handle;
        int attempts = 0;
        FileStream CreateFile(string name)
        {
            if (Interlocked.Increment(ref attempts) == 1)
            {
                writing.Set();
                if (!release.Wait(TimeSpan.FromSeconds(8)))
                    throw new TimeoutException("Placement save blocked the message pump.");
                throw new IOException("Simulated first write failure");
            }
            return File.Create(name);
        }

        try
        {
            var screen = Screen.FromHandle(handle);
            var history = new WorkspaceWindowHistory(new() { ["Center"] = screen },
                hwnd => hwnd == handle ? ((uint)Environment.ProcessId, "Placement probe") : null, path, CreateFile);
            try
            {
                PumpUntil(() => writing.IsSet);
                var responses = Task.Run(() =>
                {
                    var delays = new List<double>();
                    for (int i = 0; i < 64; i++)
                    {
                        long start = Stopwatch.GetTimestamp();
                        if (SendMessageTimeoutW(handle, 0, 0, 0, 2, 100, out _) == 0)
                            throw new TimeoutException("UI thread missed its 100 ms response deadline during a placement save.");
                        delays.Add(Stopwatch.GetElapsedTime(start).TotalMilliseconds);
                        Thread.Sleep(20);
                    }
                    return delays.Max();
                });
                int step = 0;
                PumpUntil(() =>
                {
                    // Exercise the same native bounds the desktop scan reads after a drag or resize.
                    form.Bounds = new Rectangle(40 + step % 80, 50, 360 + step % 100, 260);
                    step++;
                    return responses.IsCompleted;
                });
                Console.WriteLine($"Blocked placement write: 64 UI probes, max {responses.GetAwaiter().GetResult():F2} ms.");
                form.Bounds = new Rectangle(75, 60, 431, 293);
            }
            finally
            {
                release.Set();
                history.Dispose();
            }
            var expected = Read(handle).Normal;
            using var document = JsonDocument.Parse(File.ReadAllBytes(path));
            var saved = document.RootElement.EnumerateArray().Single();
            var bounds = Screen.FromHandle(handle).Bounds;
            if (attempts != 2 || saved.GetProperty("X").GetInt32() != expected.X - bounds.X ||
                saved.GetProperty("Y").GetInt32() != expected.Y - bounds.Y ||
                saved.GetProperty("Width").GetInt32() != expected.Width ||
                saved.GetProperty("Height").GetInt32() != expected.Height)
                throw new InvalidOperationException("Final placement was lost while a previous write was pending.");
        }
        finally { folder.Delete(recursive: true); }
    }

    private static void CheckFrozenPlacement()
    {
        var folder = Directory.CreateTempSubdirectory("VRM-wake-check-");
        try
        {
            string path = Path.Combine(folder.FullName, "history.json");
            var target = Screen.PrimaryScreen!;
            var displaced = Screen.AllScreens.FirstOrDefault(screen => screen.DeviceName != target.DeviceName) ?? target;
            var monitors = new Dictionary<string, Screen> { ["Left"] = target };
            if (target != displaced) monitors["Right"] = displaced;
            using var form = new Form { StartPosition = FormStartPosition.Manual,
                Bounds = new Rectangle(target.WorkingArea.X + 50, target.WorkingArea.Y + 40, 360, 240) };
            form.Show();
            WorkspaceWindowHistory OpenHistory() => new(monitors,
                hwnd => hwnd == form.Handle ? ((uint)Environment.ProcessId, "Wake probe") : null, path, File.Create);
            var expected = Read(form.Handle).Normal;
            using (var history = OpenHistory())
            {
                PumpUntil(() => File.Exists(path));
                history.Freeze();
                form.Bounds = new Rectangle(displaced.WorkingArea.Location, new Size(480, 360));
                form.WindowState = FormWindowState.Maximized;
            }
            using var restored = OpenHistory();
            PumpUntil(() => Screen.FromHandle(form.Handle).DeviceName == target.DeviceName &&
                form.WindowState == FormWindowState.Normal && Read(form.Handle).Normal == expected);
        }
        finally { folder.Delete(recursive: true); }
    }

    private static void CheckFullscreenRestore()
    {
        var folder = Directory.CreateTempSubdirectory("VRM-fullscreen-check-");
        try
        {
            string path = Path.Combine(folder.FullName, "history.json");
            using var form = new GamePopup { FormBorderStyle = FormBorderStyle.None, StartPosition = FormStartPosition.Manual };
            form.Show();
            nint handle = form.Handle;
            var screen = Screen.FromHandle(handle);
            WorkspaceWindowHistory OpenHistory() => new(new() { ["Center"] = screen },
                hwnd => hwnd == handle ? ((uint)Environment.ProcessId, "Fullscreen probe") : null, path, File.Create);
            form.Bounds = screen.Bounds;
            using (var history = OpenHistory())
                PumpUntil(() => File.Exists(path));
            form.Bounds = new Rectangle(screen.Bounds.Location, new Size(640, 480));
            using var restored = OpenHistory();
            PumpUntil(() => form.Bounds == screen.Bounds);
        }
        finally { folder.Delete(recursive: true); }
    }

    private static void PumpUntil(Func<bool> done)
    {
        var timeout = Stopwatch.StartNew();
        while (!done())
        {
            Application.DoEvents();
            if (timeout.Elapsed.TotalSeconds > 6) throw new TimeoutException("Placement test message loop timed out.");
            Thread.Sleep(1);
        }
    }

    private static void CheckFullscreenMonitorChoice()
    {
        if (Screen.AllScreens.Length < 2) return;
        var center = Screen.PrimaryScreen!;
        var side = Screen.AllScreens.First(screen => screen.DeviceName != center.DeviceName);
        foreach (bool maximize in new[] { false, true })
        {
            var folder = Directory.CreateTempSubdirectory("VRM-monitor-choice-");
            try
            {
                string path = Path.Combine(folder.FullName, "history.json");
                using var form = new Form { StartPosition = FormStartPosition.Manual,
                    FormBorderStyle = maximize ? FormBorderStyle.Sizable : FormBorderStyle.None,
                    Bounds = new Rectangle(center.WorkingArea.Location, new Size(320, 240)) };
                form.Show();
                WorkspaceWindowHistory OpenHistory() => new(new() { ["Center"] = center, ["Monitor 4"] = side },
                    hwnd => hwnd == form.Handle ? ((uint)Environment.ProcessId, "Monitor choice") : null, path, File.Create);
                using (var initial = OpenHistory()) PumpUntil(() => File.Exists(path));
                form.Bounds = maximize ? new Rectangle(side.WorkingArea.Location, new Size(320, 240)) : side.Bounds;
                if (maximize) form.WindowState = FormWindowState.Maximized;
                using var restored = OpenHistory();
                PumpUntil(() => File.ReadAllText(path).Contains("Monitor 4"));
                if (Screen.FromHandle(form.Handle).DeviceName != side.DeviceName)
                    throw new InvalidOperationException("Saved placement overrode the selected monitor.");
            }
            finally { folder.Delete(recursive: true); }
        }
    }

    [DllImport("user32.dll")]
    private static extern nint SendMessageTimeoutW(nint hwnd, uint message, nuint wp, nint lp, uint flags,
        uint timeoutMs, out nuint result);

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

    private sealed class GamePopup : Form
    {
        protected override CreateParams CreateParams
        {
            get
            {
                var parameters = base.CreateParams;
                parameters.Style |= unchecked((int)0x80000000); // WS_POPUP, as used by borderless games.
                return parameters;
            }
        }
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

        var stale = saved;
        int above = Screen.AllScreens.Min(display => display.Bounds.Top) - 1000;
        stale.Bounds.Top = above;
        stale.Bounds.Bottom = above + 320;
        RestoreMovedWindow(hwnd, owner, stale, panes);
        if (Read(hwnd).Normal != moved.Normal)
            throw new InvalidOperationException("Shutdown replayed an inaccessible restore rectangle.");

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
