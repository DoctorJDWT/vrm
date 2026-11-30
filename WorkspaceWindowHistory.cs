using System.ComponentModel;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using static Vrm.WorkspacePlacement;

namespace Vrm;

internal sealed class WorkspaceWindowHistory : IDisposable
{
    private static readonly string HistoryPath = Path.Combine(
        Environment.GetEnvironmentVariable("LOCALAPPDATA") ??
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "VRM", "window-placements.json");
    private readonly Dictionary<string, Screen> monitors;
    private readonly Dictionary<string, string> roles;
    private readonly Func<nint, (uint Pid, string Title)?> identify;
    private readonly EventWaitHandle? ready;
    private readonly System.Windows.Forms.Timer timer = new() { Interval = 1000 };
    private readonly Dictionary<Guid, SavedWindow> saved = [];
    private readonly Dictionary<nint, (uint Pid, string App, string Title, string TitleHash)> identities = [];
    private readonly Dictionary<nint, (uint Pid, Guid Id)> attached = [];
    private readonly Dictionary<nint, PendingMove> pending = [];
    private bool dirty, writeErrorLogged;

    private sealed record SavedWindow(Guid Id, string App, string Title, string Role,
        int X, int Y, int Width, int Height, bool Maximized);

    private sealed record OpenWindow(nint Handle, uint Pid, string App, string Title,
        string Role, Screen Screen, WindowPlacement Placement);

    private sealed record PendingMove(SavedWindow Target, int Attempts, SavedWindow? LastObserved = null);

    public static WorkspaceWindowHistory? Start(IReadOnlyList<PaneLayout> panes,
        Func<nint, (uint Pid, string Title)?> identify)
    {
        if (Environment.GetEnvironmentVariable("VRM_WINDOW_MONITORS") is not { Length: > 0 } mapping)
            return null;
        Dictionary<string, string>? devices;
        try
        {
            devices = JsonSerializer.Deserialize<Dictionary<string, string>>(mapping);
        }
        catch (JsonException error)
        {
            Console.Error.WriteLine($"Could not read VRM monitor roles: {error.Message}");
            return null;
        }
        if (devices is null)
            return null;
        var screens = panes.ToDictionary(pane => pane.Screen.DeviceName, pane => pane.Screen, StringComparer.OrdinalIgnoreCase);
        var monitors = devices.Where(pair => screens.ContainsKey(pair.Value))
            .ToDictionary(pair => pair.Key, pair => screens[pair.Value]);
        return monitors.Count == 0 ? null : new WorkspaceWindowHistory(monitors, identify);
    }

    private WorkspaceWindowHistory(Dictionary<string, Screen> monitors, Func<nint, (uint Pid, string Title)?> identify)
    {
        this.monitors = monitors;
        this.identify = identify;
        roles = monitors.ToDictionary(pair => pair.Value.DeviceName, pair => pair.Key, StringComparer.OrdinalIgnoreCase);
        if (Environment.GetEnvironmentVariable("VRM_WORKSPACE_READY_EVENT") is { Length: > 0 } signal)
            ready = EventWaitHandle.OpenExisting(signal);
        try
        {
            using var file = File.OpenRead(HistoryPath);
            foreach (var window in JsonSerializer.Deserialize<SavedWindow[]>(file) ?? [])
                if (window is { Width: > 0, Height: > 0, App.Length: > 0, Title.Length: > 0, Role.Length: > 0 })
                    saved[window.Id] = window;
        }
        catch (IOException error) when (error is FileNotFoundException or DirectoryNotFoundException) { }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException)
        {
            Console.Error.WriteLine($"Could not load VRM window placements: {error.Message}");
        }
        timer.Tick += (_, _) =>
        {
            if (ready?.WaitOne(0) != false)
                Scan(restoreNewWindows: true);
        };
        timer.Start();
    }

    private void Scan(bool restoreNewWindows)
    {
        // Windows can relocate every window to a surviving display when an adapter disappears.
        // Preserve the last positions from the intact workspace in that case.
        var active = Screen.AllScreens.ToDictionary(screen => screen.DeviceName, StringComparer.OrdinalIgnoreCase);
        if (monitors.Values.Any(screen => !active.TryGetValue(screen.DeviceName, out var current) ||
            current.Bounds != screen.Bounds || current.Primary != screen.Primary))
            return;

        foreach (nint handle in identities.Keys.Where(handle => !IsWindow(handle)).ToArray())
        {
            identities.Remove(handle);
            attached.Remove(handle);
            pending.Remove(handle);
        }

        var windows = new List<OpenWindow>();
        EnumWindows((handle, _) =>
        {
            if (!IsWindowVisible(handle) || identify(handle) is not { } info)
                return true;
            var placement = new WindowPlacement { Length = Marshal.SizeOf<WindowPlacement>() };
            if (!GetWindowPlacement(handle, ref placement) || placement.Normal.Width < 1 || placement.Normal.Height < 1)
                return true;
            // MonitorFromWindow uses pre-minimize bounds, which can survive a change to the restore rectangle.
            var screen = IsMinimized(placement) ? Screen.FromRectangle(placement.Normal) : Screen.FromHandle(handle);
            if (!roles.TryGetValue(screen.DeviceName, out string? role))
                return true;
            if (!identities.TryGetValue(handle, out var identity) || identity.Pid != info.Pid)
            {
                attached.Remove(handle);
                pending.Remove(handle);
                string? app = AppIdentity(info.Pid);
                if (app is null)
                    return true;
                identities[handle] = identity = (info.Pid, app, info.Title, Hash(info.Title));
            }
            else if (identity.Title != info.Title)
            {
                identity.Title = info.Title;
                identity.TitleHash = Hash(info.Title);
                identities[handle] = identity;
            }
            windows.Add(new(handle, info.Pid, identity.App, identity.TitleHash, role, screen, placement));
            return true;
        }, 0);

        foreach (var window in windows)
            if (attached.TryGetValue(window.Handle, out var match) && match.Pid == window.Pid &&
                monitors.ContainsKey(saved[match.Id].Role) && MoveSettled(window, restoreNewWindows))
                Remember(window, match.Id);

        if (restoreNewWindows && windows.Exists(window => !attached.ContainsKey(window.Handle)))
            AttachNewWindows(windows);
        Save();
    }

    private void AttachNewWindows(List<OpenWindow> windows)
    {
        var liveTitles = windows.ToLookup(window => (window.App, window.Title));
        var liveApps = windows.ToLookup(window => window.App);
        var savedTitles = saved.Values.ToLookup(window => (window.App, window.Title));
        var savedApps = saved.Values.ToLookup(window => window.App);
        var claimed = attached.Values.Select(match => match.Id).ToHashSet();
        foreach (var window in windows)
        {
            if (attached.ContainsKey(window.Handle) || liveTitles[(window.App, window.Title)].Count() != 1)
                continue;
            var exact = savedTitles[(window.App, window.Title)];
            if (exact.Skip(1).Any())
                continue;
            var appWindows = savedApps[window.App];
            var prior = exact.FirstOrDefault();
            // Use an app's last placement when a changing title is the only difference we can see.
            if (prior is null && appWindows.Count() == 1 && liveApps[window.App].Count() == 1)
                prior = appWindows.Single();
            if (prior is not null && !claimed.Add(prior.Id))
                continue;
            var id = prior?.Id ?? Guid.NewGuid();
            attached[window.Handle] = (window.Pid, id);
            if (prior is null)
                Remember(window, id);
            else if (monitors.TryGetValue(prior.Role, out var target) && Capture(window, id) with { Title = prior.Title } != prior)
            {
                Restore(window, prior, target);
                pending[window.Handle] = new(prior, 1);
            }
        }
    }

    private bool MoveSettled(OpenWindow window, bool retry)
    {
        if (!pending.TryGetValue(window.Handle, out var move))
            return true;
        var observed = Capture(window, move.Target.Id) with { Title = move.Target.Title };
        if ((observed.Role == move.Target.Role && observed.Maximized == move.Target.Maximized) ||
            (move.LastObserved is not null && observed != move.LastObserved))
        {
            pending.Remove(window.Handle);
            return true;
        }
        if (!retry || move.LastObserved is not null)
            return false;
        if (move.Attempts < 4)
        {
            Restore(window, move.Target, monitors[move.Target.Role]);
            pending[window.Handle] = move with { Attempts = move.Attempts + 1 };
        }
        else
        {
            pending[window.Handle] = move with { LastObserved = observed };
            Console.Error.WriteLine($"A window did not settle on its saved VRM monitor ({move.Target.Role}).");
        }
        return false;
    }

    private void Remember(OpenWindow window, Guid id)
    {
        var current = Capture(window, id);
        if (saved.TryGetValue(id, out var previous) && previous == current)
            return;
        saved[id] = current;
        dirty = true;
    }

    private static SavedWindow Capture(OpenWindow window, Guid id)
    {
        // For ordinary app windows WINDOWPLACEMENT uses workspace coordinates.
        Rectangle normal = window.Placement.Normal;
        Rectangle bounds = window.Screen.Bounds;
        return new(id, window.App, window.Title, window.Role, normal.X - bounds.X, normal.Y - bounds.Y,
            normal.Width, normal.Height, IsZoomed(window.Handle) || (window.Placement.Flags & 2) != 0);
    }

    private static bool IsMinimized(WindowPlacement placement) => placement.Show is 2 or 6 or 7;

    private static void Restore(OpenWindow window, SavedWindow prior, Screen target)
    {
        Rectangle work = target.WorkingArea;
        if (work.Width < 1 || work.Height < 1)
            return;
        int width = Math.Min(prior.Width, work.Width), height = Math.Min(prior.Height, work.Height);
        int left = target.Bounds.X + Math.Clamp(prior.X, 0, work.Width - width);
        int top = target.Bounds.Y + Math.Clamp(prior.Y, 0, work.Height - height);
        var placement = window.Placement;
        placement.Bounds = new NativeRect { Left = left, Top = top, Right = left + width, Bottom = top + height };
        placement.Min = placement.Max = new Point(-1, -1);
        placement.Flags = 4; // WPF_ASYNCWINDOWPLACEMENT
        if (IsMinimized(placement))
        {
            if (prior.Maximized)
                placement.Flags |= 2; // WPF_RESTORETOMAXIMIZED
        }
        else
        {
            // An already-maximized window can accept a new restore rectangle without leaving
            // its current monitor. Move it at normal size first, then maximize on the next scan.
            bool moveAtNormalSize = window.Role != prior.Role && IsZoomed(window.Handle);
            placement.Show = prior.Maximized && !moveAtNormalSize ? 3 : 4; // SW_SHOWMAXIMIZED or SW_SHOWNOACTIVATE
        }
        SetWindowPlacement(window.Handle, ref placement);
    }

    private static string? AppIdentity(uint pid)
    {
        try
        {
            using var process = Process.GetProcessById((int)pid);
            var path = process.MainModule?.FileName;
            return path is null ? null : Hash(path.ToUpperInvariant());
        }
        catch (Exception error) when (error is Win32Exception or ArgumentException or InvalidOperationException or NotSupportedException)
        {
            return null; // The app already exited or does not expose its executable to this process.
        }
    }

    private static string Hash(string value) => Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(value)));

    private void Save()
    {
        if (!dirty)
            return;
        string temporary = HistoryPath + ".tmp";
        try
        {
            Directory.CreateDirectory(Path.GetDirectoryName(HistoryPath)!);
            using (var file = File.Create(temporary))
            {
                JsonSerializer.Serialize(file, saved.Values);
                file.Flush(flushToDisk: true);
            }
            File.Move(temporary, HistoryPath, overwrite: true);
            dirty = writeErrorLogged = false;
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException)
        {
            if (!writeErrorLogged)
                Console.Error.WriteLine($"Could not save VRM window placements: {error.Message}");
            writeErrorLogged = true;
        }
    }

    public void Dispose()
    {
        timer.Dispose();
        ready?.Dispose();
        if (attached.Count != 0 || dirty)
            Scan(restoreNewWindows: false);
    }

    [DllImport("user32.dll")]
    private static extern bool IsWindow(nint handle);
}
