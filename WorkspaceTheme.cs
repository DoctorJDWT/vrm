using System.Drawing.Drawing2D;
using System.Text.Json;

namespace Vrm;

internal static class WorkspaceTheme
{
    // Match the Glass palette used by the Tk workspace settings.
    public static Color Surface => SystemInformation.HighContrast ? SystemColors.Window : Color.FromArgb(25, 32, 39);
    public static Color Panel => SystemInformation.HighContrast ? SystemColors.Control : Color.FromArgb(41, 52, 59);
    public static Color Edge => SystemInformation.HighContrast ? SystemColors.WindowText : Color.FromArgb(70, 86, 94);
    public static Color Outline => SystemInformation.HighContrast ? SystemColors.WindowText : Color.FromArgb(152, 162, 168);
    public static Color Text => SystemInformation.HighContrast ? SystemColors.WindowText : Color.FromArgb(237, 242, 239);
    public static Color Muted => SystemInformation.HighContrast ? SystemColors.WindowText : Color.FromArgb(172, 185, 182);
    public static Color Accent => SystemInformation.HighContrast ? SystemColors.Highlight : Color.FromArgb(152, 223, 197);
    public static Color AccentText => SystemInformation.HighContrast ? SystemColors.HighlightText : Color.FromArgb(32, 42, 48);
    public const string FontName = "Segoe UI";
    public static bool SolidDark
    {
        get
        {
            var path = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "VRM", "workspace-theme.json");
            try { return JsonSerializer.Deserialize<string>(File.ReadAllText(path)) == "Solid Dark"; }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException)
            {
                return false;
            }
        }
    }

    public static void DrawSurface(Graphics graphics, Rectangle bounds, int radius, Color outline)
    {
        float diameter = radius * 2;
        float right = bounds.Right - 0.5f, bottom = bounds.Bottom - 0.5f;
        float left = bounds.Left + 0.5f, top = bounds.Top + 0.5f;
        using var path = new GraphicsPath();
        path.AddArc(left, top, diameter, diameter, 180, 90);
        path.AddArc(right - diameter, top, diameter, diameter, 270, 90);
        path.AddArc(right - diameter, bottom - diameter, diameter, diameter, 0, 90);
        path.AddArc(left, bottom - diameter, diameter, diameter, 90, 90);
        path.CloseFigure();
        using var fill = new SolidBrush(Surface);
        using var border = new Pen(outline);
        graphics.SmoothingMode = SmoothingMode.AntiAlias;
        graphics.FillPath(fill, path);
        graphics.DrawPath(border, path);
    }

    public static Button CreateButton(string label, bool selected = false)
    {
        var button = new Button
        {
            AutoSize = true,
            AutoSizeMode = AutoSizeMode.GrowAndShrink,
            Padding = new Padding(9, 4, 9, 4),
            Text = label
        };
        if (!SystemInformation.HighContrast)
        {
            button.FlatStyle = FlatStyle.Flat;
            button.ForeColor = selected ? AccentText : Text;
            button.BackColor = selected ? Accent : Panel;
            button.FlatAppearance.BorderColor = Edge;
            if (!selected)
                button.FlatAppearance.MouseOverBackColor = Edge;
        }
        return button;
    }

    public static void ShowError(IWin32Window owner, string title, string message)
    {
        using var dialog = new Form
        {
            Text = title,
            StartPosition = FormStartPosition.CenterParent,
            FormBorderStyle = FormBorderStyle.FixedDialog,
            MaximizeBox = false,
            MinimizeBox = false,
            ShowInTaskbar = false,
            AutoScaleMode = AutoScaleMode.Dpi,
            AutoSize = true,
            AutoSizeMode = AutoSizeMode.GrowAndShrink,
            BackColor = Surface,
            ForeColor = Text
        };
        var content = new TableLayoutPanel
        {
            AutoSize = true,
            AutoSizeMode = AutoSizeMode.GrowAndShrink,
            ColumnCount = 1,
            Padding = new Padding(20, 16, 20, 16)
        };
        content.Controls.Add(new Label
        {
            AutoSize = true,
            MinimumSize = new Size(280, 0),
            MaximumSize = new Size(400, 0),
            Margin = new Padding(0, 0, 0, 16),
            Text = message,
            UseMnemonic = false
        });
        var dismiss = CreateButton("OK", selected: true);
        dismiss.Anchor = AnchorStyles.Right;
        dismiss.DialogResult = DialogResult.OK;
        content.Controls.Add(dismiss);
        dialog.Controls.Add(content);
        dialog.AcceptButton = dialog.CancelButton = dismiss;
        dialog.ShowDialog(owner);
    }
}
