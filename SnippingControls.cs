using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Automation;

namespace Vrm;

internal sealed class SnippingControls : IDisposable
{
    private const string OverlayClass = "SnipOverlayRootWindow";
    private const string CaptureModeId = "CaptureModeToggleSwitch";
    private const uint ShowAboveWithoutActivation = 0x0013; // NOMOVE | NOSIZE | NOACTIVATE
    private readonly nint projector;
    private readonly Rectangle output;
    private readonly Func<Rectangle> captureOrigin;
    private readonly Func<bool> projecting;
    private readonly Action ended;
    private readonly System.Windows.Forms.Timer timer = new() { Interval = 100 };
    private nint overlay;
    private Rectangle destination;
    private Toolbar? toolbar;
    private Task<ControlState[]>? read;
    private long nextRead;
    private bool disposed;

    public SnippingControls(nint projector, Rectangle output, Func<Rectangle> captureOrigin,
        Func<bool> projecting, Action ended)
    {
        this.projector = projector;
        this.output = output;
        this.captureOrigin = captureOrigin;
        this.projecting = projecting;
        this.ended = ended;
        timer.Tick += Update;
        timer.Start();
    }

    public bool Active => overlay != 0;

    private void Update(object? sender, EventArgs args)
    {
        nint root = FindWindow(OverlayClass, null);
        if (root != 0 && !IsWindowVisible(root)) root = 0;
        if (root != overlay)
        {
            bool wasActive = Active;
            CloseToolbar();
            read = null;
            nextRead = 0;
            overlay = root;
            if (Active) destination = captureOrigin();
            else if (wasActive) ended();
        }
        if (!Active) return;

        // Each virtual display has its own native dimmer and selection surface. Keep
        // the physical dimmer behind the projector so those surfaces stay visible.
        GetWindowThreadProcessId(overlay, out uint process);
        // Between toolbar reads we only need windows above the projector or toolbar.
        List<(nint Handle, Rectangle Bounds)>? windows = Environment.TickCount64 >= nextRead
            ? new() : null;
        bool physicalOverlayAboveProjector = false;
        bool aboveProjector = true;
        bool overlayAboveToolbar = false;
        nint toolbarHandle = toolbar?.Handle ?? 0;
        bool aboveToolbar = toolbarHandle != 0;
        EnumWindows((window, _) =>
        {
            if (window == projector) aboveProjector = false;
            if (window == toolbarHandle) aboveToolbar = false;
            if (windows is null && (!aboveProjector || physicalOverlayAboveProjector) &&
                (!aboveToolbar || overlayAboveToolbar)) return false;
            GetWindowThreadProcessId(window, out uint owner);
            if (owner != process || window == overlay || !IsWindowVisible(window) ||
                !TryGetOverlayBounds(window, out var bounds)) return true;
            windows?.Add((window, bounds));
            if (aboveProjector && bounds == output) physicalOverlayAboveProjector = true;
            if (aboveToolbar && bounds == destination) overlayAboveToolbar = true;
            return true;
        }, 0);
        if (projecting() && physicalOverlayAboveProjector)
            SetWindowPos(projector, -1, 0, 0, 0, 0, ShowAboveWithoutActivation);
        if (overlayAboveToolbar)
            SetWindowPos(toolbarHandle, -1, 0, 0, 0, 0, ShowAboveWithoutActivation);

        if (read?.IsCompletedSuccessfully == true)
        {
            var controls = read.Result;
            read = null;
            if (controls.Length != 0)
            {
                toolbar ??= new Toolbar(destination, IsCurrent);
                toolbar.UpdateControls(controls);
            }
            else if (toolbar?.Interacting != true) CloseToolbar();
        }
        else if (read?.IsCompleted == true)
        {
            read = null;
            CloseToolbar();
        }
        if (read is null && windows is { Count: > 0 })
        {
            nextRead = Environment.TickCount64 + 300;
            var target = destination;
            read = Task.Run(() => ReadToolbar(windows, target));
        }
    }

    private bool IsCurrent(nint window) =>
        !disposed && IsWindowVisible(window) && IsWindowVisible(overlay);

    private static bool TryGetOverlayBounds(nint window, out Rectangle bounds)
    {
        var name = new StringBuilder(32);
        bounds = Rectangle.Empty;
        if (GetClassName(window, name, name.Capacity) == 0 || name.ToString() != "XamlWindow" ||
            !GetWindowRect(window, out var rect)) return false;
        bounds = Rectangle.FromLTRB(rect.Left, rect.Top, rect.Right, rect.Bottom);
        return true;
    }

    private static readonly PropertyCondition CaptureMode =
        new(AutomationElement.AutomationIdProperty, CaptureModeId);

    private sealed record ControlState(nint Window, AutomationElement Element, string Id, string Label,
        AutomationPattern Pattern, bool Checked, bool Expanded = false);

    private static ControlState[] ReadToolbar(List<(nint Handle, Rectangle Bounds)> windows, Rectangle target)
    {
        try
        {
            foreach (var (window, bounds) in windows)
            {
                var source = AutomationElement.FromHandle(window);
                var mode = source.FindFirst(TreeScope.Descendants, CaptureMode);
                if (mode is null || mode.Current.IsOffscreen) continue;
                if (bounds == target) return [];

                // Read the controls Windows actually offers. Their names and availability
                // depend on the Snipping Tool version, language and active capture mode.
                var items = new List<ControlState>();
                var modeBounds = mode.Current.BoundingRectangle;
                foreach (AutomationElement element in source.FindAll(TreeScope.Descendants, Condition.TrueCondition))
                {
                    var info = element.Current;
                    var rect = info.BoundingRectangle;
                    if (info.IsOffscreen || !info.IsEnabled || rect.IsEmpty || info.Name.Length == 0 ||
                        rect.Top >= modeBounds.Bottom || rect.Bottom <= modeBounds.Top) continue;
                    if (element.TryGetCurrentPattern(TogglePattern.Pattern, out var toggle))
                        items.Add(new(window, element, info.AutomationId, info.Name, TogglePattern.Pattern,
                            ((TogglePattern)toggle).Current.ToggleState == ToggleState.On));
                    else if (element.TryGetCurrentPattern(ExpandCollapsePattern.Pattern, out var expand))
                    {
                        string label = element.TryGetCurrentPattern(SelectionPattern.Pattern, out var selection)
                            ? ((SelectionPattern)selection).Current.GetSelection().FirstOrDefault()?.Current.Name ?? info.Name
                            : info.Name;
                        items.Add(new(window, element, info.AutomationId, label, ExpandCollapsePattern.Pattern, false,
                            ((ExpandCollapsePattern)expand).Current.ExpandCollapseState == ExpandCollapseState.Expanded));
                    }
                    else if (element.TryGetCurrentPattern(InvokePattern.Pattern, out _))
                        items.Add(new(window, element, info.AutomationId, info.Name, InvokePattern.Pattern, false));
                }
                return items.ToArray();
            }
        }
        catch (Exception error) when (error is ElementNotAvailableException or COMException or InvalidOperationException)
        {
            // Windows can replace the toolbar while a capture is starting or finishing.
        }
        return [];
    }

    private void CloseToolbar()
    {
        toolbar?.Dispose();
        toolbar = null;
    }

    public void Dispose()
    {
        disposed = true;
        timer.Dispose();
        CloseToolbar();
    }

    private sealed class Toolbar : Form
    {
        private readonly Rectangle destination;
        private readonly Func<nint, bool> isCurrent;
        private readonly FlowLayoutPanel buttons = new() { AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink };
        private ControlState[] controls = [];
        private FlowLayoutPanel? choices;
        private bool acting;
        public bool Interacting => acting || choices is not null;

        public Toolbar(Rectangle destination, Func<nint, bool> isCurrent)
        {
            this.destination = destination;
            this.isCurrent = isCurrent;
            Text = "Snipping Tool controls";
            StartPosition = FormStartPosition.Manual;
            Location = destination.Location;
            FormBorderStyle = FormBorderStyle.None;
            ShowInTaskbar = false;
            TopMost = true;
            AutoSize = true;
            AutoSizeMode = AutoSizeMode.GrowAndShrink;
            BackColor = WorkspaceTheme.Surface;
            buttons.Padding = new Padding(5);
            buttons.MaximumSize = new Size(destination.Width, 0);
            Controls.Add(buttons);
        }

        protected override bool ShowWithoutActivation => true;
        protected override CreateParams CreateParams
        {
            get
            {
                var parameters = base.CreateParams;
                parameters.ExStyle |= 0x08000080; // WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
                return parameters;
            }
        }

        public void UpdateControls(ControlState[] updated)
        {
            if (acting) return;
            if (choices is not null)
            {
                if (updated.Any(item => item.Expanded)) return;
                CloseChoices();
            }
            var previous = controls;
            controls = updated;
            if (previous.Length == updated.Length && previous.Zip(updated).All(pair =>
                pair.First.Label == pair.Second.Label && pair.First.Checked == pair.Second.Checked &&
                pair.First.Id == pair.Second.Id)) return;
            buttons.SuspendLayout();
            while (buttons.Controls.Count > 0) buttons.Controls[0].Dispose();
            for (int i = 0; i < controls.Length; i++)
            {
                int index = i;
                var item = controls[index];
                if (item.Id == CaptureModeId)
                {
                    AddButton(index, "Screenshot", !item.Checked, enableVideo: false);
                    AddButton(index, "Video", item.Checked, enableVideo: true);
                }
                else
                {
                    string label = item.Pattern == ExpandCollapsePattern.Pattern ? item.Label + " ▾" : item.Label;
                    AddButton(index, label, item.Checked);
                }
            }
            buttons.ResumeLayout();
            if (!Visible)
            {
                Show();
                SetWindowPos(Handle, -1, 0, 0, 0, 0, ShowAboveWithoutActivation);
            }
            Recenter();
        }

        private void Recenter()
        {
            PerformLayout();
            Location = new Point(destination.Left + Math.Max(0, (destination.Width - Width) / 2), destination.Top + 12);
        }

        private void AddButton(int index, string label, bool selected, bool? enableVideo = null)
        {
            var button = WorkspaceTheme.CreateButton(label, selected);
            button.Click += async (_, _) => await ActivateControl(controls[index], enableVideo);
            buttons.Controls.Add(button);
        }

        private async Task ActivateControl(ControlState item, bool? enableVideo)
        {
            if (acting || !isCurrent(item.Window)) return;
            acting = true;
            try
            {
                if (item.Pattern != ExpandCollapsePattern.Pattern)
                {
                    await Task.Run(() =>
                    {
                        var pattern = item.Element.GetCurrentPattern(item.Pattern);
                        if (pattern is TogglePattern toggle &&
                            (enableVideo is null || enableVideo != (toggle.Current.ToggleState == ToggleState.On))) toggle.Toggle();
                        else if (pattern is InvokePattern invoke) invoke.Invoke();
                    });
                    return;
                }
                if (choices is not null)
                {
                    CloseChoices();
                    await CloseNativeMenu(item);
                    return;
                }
                var options = await Task.Run(async () =>
                {
                    ((ExpandCollapsePattern)item.Element.GetCurrentPattern(item.Pattern)).Expand();
                    // XAML populates the accessibility tree after opening the dropdown.
                    await Task.Delay(100);
                    var choices = new List<(string Name, SelectionItemPattern Pattern)>();
                    foreach (AutomationElement option in item.Element.FindAll(TreeScope.Descendants, Condition.TrueCondition))
                        if (!option.Current.IsOffscreen && option.TryGetCurrentPattern(SelectionItemPattern.Pattern, out var choice))
                            choices.Add((option.Current.Name, (SelectionItemPattern)choice));
                    return choices;
                });
                if (IsDisposed || !isCurrent(item.Window) || options.Count == 0)
                {
                    await CloseNativeMenu(item);
                    return;
                }
                choices = new FlowLayoutPanel
                {
                    AutoSize = true,
                    AutoSizeMode = AutoSizeMode.GrowAndShrink,
                    MaximumSize = new Size(destination.Width - buttons.Padding.Horizontal, 0)
                };
                foreach (var (name, pattern) in options)
                {
                    var button = WorkspaceTheme.CreateButton(name, name == item.Label);
                    button.Click += async (_, _) =>
                    {
                        if (acting) return;
                        acting = true;
                        CloseChoices();
                        await RunAutomation(pattern.Select);
                        await CloseNativeMenu(item);
                        acting = false;
                    };
                    choices.Controls.Add(button);
                }
                buttons.SetFlowBreak(buttons.Controls[buttons.Controls.Count - 1], true);
                buttons.Controls.Add(choices);
                Recenter();
            }
            catch (Exception error) when (error is ElementNotAvailableException or COMException or InvalidOperationException) { }
            finally { acting = false; }
        }

        private void CloseChoices()
        {
            choices?.Dispose();
            choices = null;
            Recenter();
        }

        private static Task CloseNativeMenu(ControlState item) => RunAutomation(() =>
            ((ExpandCollapsePattern)item.Element.GetCurrentPattern(item.Pattern)).Collapse());

        private static async Task RunAutomation(Action action)
        {
            try { await Task.Run(action); }
            catch (Exception error) when (error is ElementNotAvailableException or COMException or InvalidOperationException) { }
        }

    }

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
