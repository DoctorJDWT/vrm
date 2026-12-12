using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Runtime.InteropServices;

namespace Vrm;

internal sealed class WorkspaceTray : NativeWindow, IDisposable
{
    private const uint IconId = 1;
    private const uint AddIcon = 0, DeleteIcon = 2;
    private const int TrayMessage = 0x8000; // WM_APP on the tray window.
    private static readonly uint TaskbarCreated = RegisterWindowMessage("TaskbarCreated");
    private readonly ContextMenuStrip menu = new() { ShowImageMargin = false, ShowItemToolTips = true, Padding = new Padding(5) };
    private readonly System.Windows.Forms.Timer registrationTimer = new() { Interval = 3000 };
    private readonly Icon artwork;

    public WorkspaceTray(Action settings, Action? recenter, Action toggle, Func<bool> hidden, Action toggleFps,
        Func<bool> fpsVisible, Action? restart, Action close, bool canHide)
    {
        artwork = Icon.ExtractAssociatedIcon(Application.ExecutablePath) ?? (Icon)SystemIcons.Application.Clone();
        var glass = new GlassRenderer();
        menu.Items.Add("Settings", null, (_, _) => settings());
        if (recenter is not null)
            menu.Items.Add("Recenter", null, (_, _) => recenter());
        menu.Items.Add(new ToolStripSeparator());
        var visibility = menu.Items.Add("Hide workspace", null, (_, _) => toggle());
        visibility.Enabled = canHide;
        var fps = menu.Items.Add("Hide FPS", null, (_, _) => toggleFps());
        menu.Items.Add(new ToolStripSeparator());
        if (restart is not null)
            menu.Items.Add("Restart workspace", null, (_, _) => restart()).ToolTipText = "Reopens VRM in the current mode.";
        menu.Items.Add("Close workspace", null, (_, _) => close()).ToolTipText = "Exits VRM and restores your physical desktop.";
        foreach (ToolStripItem item in menu.Items)
            if (item is ToolStripMenuItem) item.Padding = new Padding(14, 7, 24, 7);
        menu.Opening += (_, _) =>
        {
            visibility.Text = hidden() ? "Show workspace" : "Hide workspace";
            fps.Text = fpsVisible() ? "Hide FPS" : "Show FPS";
            if (SystemInformation.HighContrast)
            {
                menu.RenderMode = ToolStripRenderMode.System;
                menu.ForeColor = SystemColors.MenuText;
            }
            else
            {
                menu.Renderer = glass;
                menu.ForeColor = WorkspaceTheme.Text;
                glass.SetBackdrop(menu);
            }
        };
        CreateHandle(new CreateParams());
        EnsureRegistered();
        registrationTimer.Tick += (_, _) => EnsureRegistered();
        registrationTimer.Start();
    }

    private void EnsureRegistered()
    {
        // Explorer can reject or lose an icon during a display change without broadcasting TaskbarCreated.
        var identity = new NotifyIconIdentifier
        {
            Size = (uint)Marshal.SizeOf<NotifyIconIdentifier>(), Window = Handle, Id = IconId
        };
        if (Shell_NotifyIconGetRect(in identity, out _) >= 0)
            return;

        var data = IconData();
        data.Flags = 0x07; // NIF_MESSAGE | NIF_ICON | NIF_TIP
        data.Callback = TrayMessage;
        data.Icon = artwork.Handle;
        data.Tooltip = "VRM workspace";
        Shell_NotifyIcon(AddIcon, in data);
    }

    private NotifyIconData IconData() => new()
    {
        Size = (uint)Marshal.SizeOf<NotifyIconData>(), Window = Handle, Id = IconId
    };

    protected override void WndProc(ref Message message)
    {
        if ((uint)message.Msg == TaskbarCreated)
        {
            EnsureRegistered();
            return;
        }
        if (message.Msg == TrayMessage)
        {
            const int leftButtonUp = 0x0202, rightButtonUp = 0x0205;
            int notification = (int)message.LParam;
            if (notification is leftButtonUp or rightButtonUp && !menu.Visible)
            {
                SetForegroundWindow(Handle);
                var direction = notification == rightButtonUp
                    ? ToolStripDropDownDirection.AboveLeft : ToolStripDropDownDirection.Default;
                menu.Show(Cursor.Position, direction);
                PostMessage(Handle, 0, 0, 0); // WM_NULL lets the shell dismiss the menu normally.
            }
            return;
        }
        base.WndProc(ref message);
    }

    public void Dispose()
    {
        registrationTimer.Dispose();
        var data = IconData();
        Shell_NotifyIcon(DeleteIcon, in data);
        DestroyHandle();
        menu.Dispose();
        artwork.Dispose();
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct NotifyIconIdentifier
    {
        public uint Size;
        public nint Window;
        public uint Id;
        public Guid Guid;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct NativeRect { public int Left, Top, Right, Bottom; }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct NotifyIconData
    {
        public uint Size;
        public nint Window;
        public uint Id, Flags, Callback;
        public nint Icon;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 128)] public string Tooltip;
        public uint State, StateMask;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 256)] public string Info;
        public uint TimeoutOrVersion;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 64)] public string InfoTitle;
        public uint InfoFlags;
        public Guid Guid;
        public nint BalloonIcon;
    }

    [DllImport("shell32.dll", EntryPoint = "Shell_NotifyIconW")]
    private static extern bool Shell_NotifyIcon(uint operation, in NotifyIconData data);

    [DllImport("shell32.dll", ExactSpelling = true)]
    private static extern int Shell_NotifyIconGetRect(in NotifyIconIdentifier identity, out NativeRect bounds);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern uint RegisterWindowMessage(string name);

    [DllImport("user32.dll")]
    private static extern bool SetForegroundWindow(nint window);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern bool PostMessage(nint window, uint message, nint wparam, nint lparam);

    private sealed class GlassRenderer : ToolStripProfessionalRenderer
    {
        private Color top = WorkspaceTheme.Panel, bottom = WorkspaceTheme.Surface;
        public void SetBackdrop(ContextMenuStrip menu)
        {
            top = bottom = WorkspaceTheme.Surface;
            if (WorkspaceTheme.SolidDark) return;
            var point = Cursor.Position;
            var size = menu.GetPreferredSize(Size.Empty);
            var area = Screen.FromPoint(point).WorkingArea;
            int x = Math.Clamp(point.X-size.Width/2, area.Left, Math.Max(area.Left, area.Right-size.Width));
            int y = Math.Clamp(point.Y-size.Height, area.Top, Math.Max(area.Top, area.Bottom-size.Height));
            try
            {
                using var sample = new Bitmap(Math.Max(2,size.Width), Math.Max(2,size.Height), PixelFormat.Format32bppRgb);
                using (var graphics = Graphics.FromImage(sample))
                    graphics.CopyFromScreen(x, y, 0, 0, sample.Size);
                using var blur = new Bitmap(sample, 1, 2);
                top = Tint(blur.GetPixel(0, 0), WorkspaceTheme.Panel);
                bottom = Tint(blur.GetPixel(0, 1), WorkspaceTheme.Surface);
            }
            catch (System.ComponentModel.Win32Exception) { /* Keep the last tint on a desktop switch. */ }
        }
        private static Color Tint(Color sample, Color surface) =>
            Color.FromArgb(surface.R + sample.R / 12, surface.G + sample.G / 12, surface.B + sample.B / 12);
        protected override void OnRenderToolStripBackground(ToolStripRenderEventArgs e)
        {
            var bounds = e.ToolStrip.ClientRectangle;
            using Brush fill = top == bottom ? new SolidBrush(top) : new LinearGradientBrush(bounds, top, bottom, 72f);
            e.Graphics.FillRectangle(fill, bounds);
        }
        protected override void OnRenderMenuItemBackground(ToolStripItemRenderEventArgs e)
        {
            if (!e.Item.Selected || !e.Item.Enabled) return;
            int radius = Math.Max(3, e.ToolStrip!.DeviceDpi * 5 / 96);
            var bounds = new Rectangle(2, 1, e.Item.Width - 4, e.Item.Height - 2);
            using var brush = new SolidBrush(Color.FromArgb(42, WorkspaceTheme.Accent));
            var state = e.Graphics.Save();
            e.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
            e.Graphics.FillRoundedRectangle(brush, bounds, new Size(radius, radius));
            e.Graphics.Restore(state);
        }
        protected override void OnRenderToolStripBorder(ToolStripRenderEventArgs e)
        {
            using var border = new Pen(WorkspaceTheme.Edge);
            var bounds = e.ToolStrip.ClientRectangle;
            e.Graphics.DrawRectangle(border, 0, 0, bounds.Width - 1, bounds.Height - 1);
        }
        protected override void OnRenderSeparator(ToolStripSeparatorRenderEventArgs e)
        {
            using var border = new Pen(WorkspaceTheme.Edge);
            int y = e.Item.Height / 2;
            e.Graphics.DrawLine(border, 14, y, e.Item.Width - 14, y);
        }
        protected override void OnRenderItemText(ToolStripItemTextRenderEventArgs e)
        {
            e.TextColor = !e.Item.Enabled ? WorkspaceTheme.Muted
                : e.Item.Selected ? WorkspaceTheme.Accent : WorkspaceTheme.Text;
            base.OnRenderItemText(e);
        }
    }
}
