namespace Vrm;

internal sealed class LivePanelTestApp : Form
{
    private readonly (string Name, Rectangle Bounds)[] targets =
    [
        ("Top left", new(28, 112, 198, 66)),
        ("Top right", new(494, 112, 198, 66)),
        ("Center", new(261, 190, 198, 66)),
        ("Bottom left", new(28, 268, 198, 66)),
        ("Bottom right", new(494, 268, 198, 66)),
    ];
    private readonly int[] clicks = new int[5];
    private int lastClicked = -1;

    public LivePanelTestApp()
    {
        Text = "VRM Live App Test";
        AutoScaleMode = AutoScaleMode.None;
        FormBorderStyle = FormBorderStyle.None;
        StartPosition = FormStartPosition.CenterScreen;
        ClientSize = new(720, 405);
        DoubleBuffered = true;
        BackColor = Color.FromArgb(31, 33, 36);
    }

    protected override void WndProc(ref Message message)
    {
        const int leftButtonUp = 0x0202;
        if (message.Msg == leftButtonUp)
        {
            int position = unchecked((int)message.LParam);
            var point = new Point(unchecked((short)position), unchecked((short)(position >> 16)));
            var index = Array.FindIndex(targets, target => target.Bounds.Contains(point));
            if (index >= 0)
            {
                lastClicked = index;
                clicks[index]++;
                Console.WriteLine($"Live app received {targets[index].Name} at {point.X},{point.Y}.");
                Refresh();
            }
        }
        base.WndProc(ref message);
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        base.OnPaint(e);
        using var heading = new Font("Segoe UI", 21, FontStyle.Bold, GraphicsUnit.Pixel);
        using var text = new Font("Segoe UI", 16, FontStyle.Regular, GraphicsUnit.Pixel);
        using var border = new Pen(Color.FromArgb(109, 115, 121), 2);
        using var normal = new SolidBrush(Color.FromArgb(52, 57, 63));
        using var selected = new SolidBrush(Color.FromArgb(69, 105, 88));
        using var subdued = new SolidBrush(Color.FromArgb(189, 195, 202));
        var g = e.Graphics;
        g.DrawRectangle(border, 1, 1, ClientSize.Width - 3, ClientSize.Height - 3);
        g.DrawString("Live Windows app", heading, Brushes.White, 27, 24);
        g.DrawString("Click a target on the panel, then lean and try another.", text, subdued, 28, 63);
        for (int i = 0; i < targets.Length; i++)
        {
            var (name, bounds) = targets[i];
            g.FillRectangle(i == lastClicked ? selected : normal, bounds);
            g.DrawString($"{name}   {clicks[i]}", text, Brushes.White, bounds.X + 14, bounds.Y + 20);
        }
        string result = lastClicked < 0 ? "No clicks yet" : $"Last click: {targets[lastClicked].Name}";
        g.DrawString(result, text, subdued, 28, 363);
    }
}
