namespace Vrm;

internal sealed class PlacementSafety
{
    private sealed class State(uint owner, long now)
    {
        public readonly uint Owner = owner;
        public long Ready = now + 600;
        public long Due, Deadline, NextMove, LastRequest;
        public int Attempts;
        public bool KeepCurrent, Inspected;
    }

    private readonly Dictionary<nint, State> windows = [];

    public static bool Accessible(Rectangle normal, Rectangle work)
    {
        if (normal.Width <= 0 || normal.Height <= 0 || work.Width <= 0 || work.Height <= 0) return false;
        long width = Math.Min((long)normal.X + normal.Width, work.Right) - Math.Max(normal.X, work.Left);
        long height = Math.Min((long)normal.Y + Math.Min(48, normal.Height), work.Bottom) - Math.Max(normal.Y, work.Top);
        return width >= Math.Min(64, normal.Width) && height >= Math.Min(16, normal.Height);
    }

    public static bool Reachable(Rectangle normal, IEnumerable<Screen> screens) =>
        screens.Any(screen => Accessible(normal, new Rectangle(screen.Bounds.Location, screen.WorkingArea.Size)));

    public static Rectangle Center(Rectangle normal, Rectangle area)
    {
        int width = Math.Min(area.Width, normal.Width), height = Math.Min(area.Height, normal.Height);
        return new(area.X + (area.Width - width) / 2, area.Y + (area.Height - height) / 2, width, height);
    }

    private State Get(nint handle, uint owner, long now)
    {
        if (!windows.TryGetValue(handle, out var state) || state.Owner != owner)
            windows[handle] = state = new(owner, now);
        return state;
    }

    public void Queue(nint handle, uint owner, long now, bool dragEnd = false)
    {
        var state = Get(handle, owner, now);
        if (dragEnd)
        {
            state.KeepCurrent = true;
            state.Attempts = 0;
            state.Ready = state.NextMove = now;
            state.Deadline = now + 100;
        }
        if (state.Deadline == 0) state.Deadline = now + 1500;
        state.Due = Math.Max(state.Ready, Math.Min(state.Deadline, now + 150));
    }

    public (nint Handle, uint Owner)[] Drain(long now)
    {
        var due = windows.Where(pair => pair.Value.Deadline != 0 && pair.Value.Due <= now)
            .Take(32).Select(pair => (Handle: pair.Key, pair.Value.Owner)).ToArray();
        foreach (var item in due)
        {
            var state = windows[item.Handle];
            state.Deadline = 0;
            state.Inspected = true;
        }
        return due;
    }

    public bool Ready(nint handle, uint owner, long now)
    {
        var state = Get(handle, owner, now);
        return now >= state.Ready && now >= state.NextMove && (state.Inspected || state.Deadline == 0);
    }

    public bool KeepCurrent(nint handle, uint owner) =>
        windows.TryGetValue(handle, out var state) && state.Owner == owner && state.KeepCurrent;

    public bool TryMove(nint handle, uint owner, long now, bool recovery = false)
    {
        var state = Get(handle, owner, now);
        if (now - state.LastRequest > 5000) state.Attempts = 0;
        state.LastRequest = now;
        if (now < state.Ready || now < state.NextMove || state.Attempts >= 4) return false;
        state.Attempts++;
        state.NextMove = now + 750;
        state.KeepCurrent |= recovery;
        return true;
    }

    public void Forget(nint handle) => windows.Remove(handle);
    public void Clear() => windows.Clear();
}
