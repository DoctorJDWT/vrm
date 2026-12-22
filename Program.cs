using System.Drawing;
using System.Globalization;

namespace Vrm;

internal static class Program
{
    [STAThread]
    private static int Main(string[] args)
    {
        Application.SetHighDpiMode(HighDpiMode.PerMonitorV2);
        Application.EnableVisualStyles();

        try
        {
            if (args is ["--panel-test-app"])
            {
                using var testApp = new LivePanelTestApp();
                Application.Run(testApp);
                return 0;
            }

            var screens = Screen.AllScreens.OrderBy(screen => screen.DeviceName, StringComparer.Ordinal).ToArray();
            if (args.Length == 0 || args is ["--list"] or ["--help"])
            {
                var signals = DisplaySignals.Read();
                foreach (var screen in screens)
                {
                    var signal = signals.GetValueOrDefault(screen.DeviceName);
                    string primary = screen.Primary ? "  primary" : "";
                    string name = signal?.MonitorName is string monitor ? $"  {monitor}" : "";
                    Console.WriteLine($"{DisplayNumber(screen)}  {screen.DeviceName}{primary}{name}  desktop {screen.Bounds}  active signal {signal?.Timing ?? "unavailable"}");
                }
                Console.WriteLine("Usage: Vrm --source <display> [--output <display>] [--side <display> [--right-side <display>]] [--size <width>x<height>] [--split] [--demo] [--seconds <n>]");
                Console.WriteLine("       Vrm --mirror-desktop --side <display> --right-side <display> [--output <display>] [--demo] [--seconds <n>]");
                Console.WriteLine("       Vrm --window-zones <count> --output <display> [--source <primary display>]");
                return 0;
            }

            if (args is ["--ensure-virtual-sdr", _, ..])
                return DisplaySignals.EnsureSdr(args.Skip(1), DisplaySignals.Read()) ? 2 : 0;

            var options = Parse(args);
            Screen FindDisplay(string number) => screens.SingleOrDefault(screen => DisplayNumber(screen) == number)
                ?? throw new ArgumentException($"Display {number} is unavailable. Run with --list.");
            Screen Find(string key) => FindDisplay(options[key]);
            var output = options.ContainsKey("--output") ? Find("--output") : Screen.PrimaryScreen!;
            if (options.TryGetValue("--window-zones", out string? zoneCount))
            {
                int count = int.Parse(zoneCount, CultureInfo.InvariantCulture);
                if (count is < 1 or > 9) throw new ArgumentException("Choose one through nine window zones.");
                var area = new Rectangle(Point.Empty, output.Bounds.Size);
                var desktop = options.ContainsKey("--source") ? Find("--source") : output;
                if (desktop != output && !desktop.Primary)
                    throw new ArgumentException("The virtual home display must be the Windows primary display.");
                int.TryParse(Environment.GetEnvironmentVariable("VRM_HOME_ZONE_INDEX"), out int home);
                var zones = Enumerable.Range(0, count).Select(_ => new PaneLayout(desktop, area, desktop.Bounds)).ToList();
                using var workspace = new Projector(output, zones, 0, false, true,
                    new ProjectedWindows(count, desktop.Bounds, desktop != output) { MainZone = Math.Clamp(home, 0, count - 1) });
                Application.Run(workspace);
                return workspace.ExitCode;
            }
            bool mirror = options.ContainsKey("--mirror-desktop");
            var source = mirror ? output : Find("--source");
            var side = options.ContainsKey("--side") ? Find("--side") : null;
            var right = options.ContainsKey("--right-side") ? Find("--right-side") : null;
            bool tracked = options.ContainsKey("--tracked");
            bool split = tracked || options.ContainsKey("--split");
            var sources = new List<Screen> { source };
            if (side != null) sources.Add(side);
            if (right != null) sources.Add(right);
            if (options.TryGetValue("--extra-sources", out var extras))
                sources.AddRange(extras.Split(',').Select(FindDisplay));
            if (sources.Skip(mirror ? 1 : 0).Contains(output) || sources.Distinct().Count() != sources.Count)
                throw new ArgumentException("Choose different displays for the output and each source.");
            var layouts = tracked && sources.Count == 1
                ? new List<PaneLayout> { new(source, new Rectangle(Point.Empty, output.Bounds.Size), source.Bounds) }
                : split ? SplitLayout(output, sources)
                : mirror
                    ? MirrorLayout(output, side!, right!)
                    : ExtendedLayout(output, source, side, right, options.GetValueOrDefault("--size"));

            int seconds = options.TryGetValue("--seconds", out var duration)
                ? int.Parse(duration, CultureInfo.InvariantCulture)
                : 0;
            if (seconds < 0)
                throw new ArgumentException("Duration must be zero or greater.");

            var demos = options.ContainsKey("--demo") ? layouts.Select((pane, index) => new DemoWindow(pane, index, !mirror && right is not null)).ToArray() : [];
            try
            {
                foreach (var demo in demos)
                {
                    demo.Show();
                    if (mirror)
                        demo.Refresh();
                }
                using var projector = new Projector(output, layouts, seconds, split, tracked);
                Application.Run(projector);
                return projector.ExitCode;
            }
            finally
            {
                foreach (var demo in demos)
                    demo.Dispose();
            }
        }
        catch (Exception error)
        {
            Console.Error.WriteLine(error.Message);
            return 1;
        }
    }

    private static Dictionary<string, string> Parse(string[] args)
    {
        var values = new Dictionary<string, string>(StringComparer.Ordinal);
        for (int index = 0; index < args.Length; index++)
        {
            string flag = args[index];
            if (flag is "--demo" or "--mirror-desktop" or "--split" or "--tracked")
                values.Add(flag, "");
            else if ((flag is "--source" or "--output" or "--side" or "--right-side" or "--extra-sources" or "--size" or "--seconds" or "--window-zones") && index + 1 < args.Length)
                values.Add(flag, args[++index]);
            else
                throw new ArgumentException($"Invalid argument: {flag}. Run with --list for usage.");
        }
        if (values.ContainsKey("--window-zones") && values.Keys.All(k => k is "--window-zones" or "--tracked" or "--output" or "--source"))
            return values;
        if (values.ContainsKey("--mirror-desktop"))
        {
            if (values.ContainsKey("--source") || values.ContainsKey("--size") ||
                !values.ContainsKey("--side") || !values.ContainsKey("--right-side"))
                throw new ArgumentException("Mirror mode needs --side and --right-side, with the output desktop as the center.");
        }
        else if (!values.ContainsKey("--source") || (values.ContainsKey("--right-side") && !values.ContainsKey("--side")))
            throw new ArgumentException("Specify --source and use --side with --right-side. Run with --list.");
        if (values.ContainsKey("--extra-sources") && !values.ContainsKey("--tracked"))
            throw new ArgumentException("Additional sources require tracked mode.");
        if (values.ContainsKey("--tracked") &&
            (values.ContainsKey("--mirror-desktop") || values.ContainsKey("--size") || values.ContainsKey("--split") ||
             values.ContainsKey("--side") != values.ContainsKey("--right-side")))
            throw new ArgumentException("Tracked mode needs full source displays.");
        if (values.ContainsKey("--split") && (values.ContainsKey("--mirror-desktop") || values.ContainsKey("--size") ||
            !values.ContainsKey("--side") || !values.ContainsKey("--right-side")))
            throw new ArgumentException("Split mode needs three distinct source displays.");
        return values;
    }

    private static List<PaneLayout> SplitLayout(Screen output, IReadOnlyList<Screen> sources)
    {
        var bounds = sources.Select(screen => screen.Bounds).ToArray();
        var reachable = new HashSet<Rectangle> { bounds[0] };
        var pending = new Queue<Rectangle>();
        pending.Enqueue(bounds[0]);
        while (pending.TryDequeue(out var connected))
            foreach (var candidate in bounds)
                if (ShareEdge(connected, candidate) && reachable.Add(candidate))
                    pending.Enqueue(candidate);
        if (reachable.Count != bounds.Length)
            throw new ArgumentException("In Windows Display Settings, arrange the virtual displays so you can reach each one without crossing a physical display.");

        var desktop = bounds.Aggregate(Rectangle.Union);
        double scale = Math.Min(1, Math.Min((double)output.Bounds.Width / desktop.Width,
            (double)output.Bounds.Height / desktop.Height));
        int Scale(int value) => (int)Math.Round(value * scale);
        int left = (output.Bounds.Width - Scale(desktop.Width)) / 2;
        int top = (output.Bounds.Height - Scale(desktop.Height)) / 2;
        return sources.Select(screen =>
        {
            Rectangle source = screen.Bounds;
            var destination = Rectangle.FromLTRB(left + Scale(source.Left - desktop.Left), top + Scale(source.Top - desktop.Top),
                left + Scale(source.Right - desktop.Left), top + Scale(source.Bottom - desktop.Top));
            return new PaneLayout(screen, destination, source);
        }).ToList();
    }

    private static bool ShareEdge(Rectangle first, Rectangle second) =>
        ((first.Right == second.Left || second.Right == first.Left) &&
            Math.Max(first.Top, second.Top) < Math.Min(first.Bottom, second.Bottom)) ||
        ((first.Bottom == second.Top || second.Bottom == first.Top) &&
            Math.Max(first.Left, second.Left) < Math.Min(first.Right, second.Right));

    private static List<PaneLayout> ExtendedLayout(Screen output, Screen source, Screen? side, Screen? right, string? requestedSize)
    {
        Size size = requestedSize is null ? DefaultSize(output, source) : ParseSize(requestedSize);
        var center = Centered(size, new Rectangle(Point.Empty, output.Bounds.Size));
        var centerPane = new PaneLayout(source, center, Centered(size, source.Bounds));
        if (right is not null)
            return RightColumns(output, centerPane, side!, right, allowUpscale: false);
        var layouts = new List<PaneLayout> { centerPane };
        if (side is not null)
        {
            var width = Math.Min(center.Left - 16, side.Bounds.Width);
            var height = Math.Min(center.Height, side.Bounds.Height);
            if (width < 160)
                throw new ArgumentException("Reduce the center width to leave room for the side pane.");
            var sideSize = new Size(width, height);
            var gutter = new Rectangle(0, 0, center.Left, output.Bounds.Height);
            layouts.Add(new(side, Centered(sideSize, gutter), Centered(sideSize, side.Bounds)));
        }
        return layouts;
    }

    private static List<PaneLayout> MirrorLayout(Screen output, Screen firstSide, Screen secondSide)
    {
        var desktop = new Rectangle(Point.Empty, output.Bounds.Size);
        var center = Centered(Fit(output.Bounds.Size, new Size(desktop.Width / 2, desktop.Height / 2)), desktop);
        return RightColumns(output, new PaneLayout(output, center, output.Bounds), firstSide, secondSide, allowUpscale: true);
    }

    private static List<PaneLayout> RightColumns(Screen output, PaneLayout centerPane, Screen firstSide, Screen secondSide, bool allowUpscale)
    {
        const int gap = 16;
        var desktop = new Rectangle(Point.Empty, output.Bounds.Size);
        var center = centerPane.Destination;
        int columnWidth = (desktop.Right - center.Right - 3 * gap) / 2;
        if (columnWidth < 80)
            throw new ArgumentException("The output is too small for two side panes.");
        var firstColumn = new Rectangle(center.Right + gap, center.Top, columnWidth, center.Height);
        var secondColumn = firstColumn with { X = firstColumn.Right + gap };
        PaneLayout SidePane(Screen screen, Rectangle column)
        {
            Size available = allowUpscale ? column.Size : new(Math.Min(column.Width, screen.Bounds.Width), Math.Min(column.Height, screen.Bounds.Height));
            return new(screen, Centered(Fit(screen.Bounds.Size, available), column), screen.Bounds);
        }
        return [centerPane, SidePane(firstSide, firstColumn), SidePane(secondSide, secondColumn)];
    }

    private static Size Fit(Size source, Size bounds)
    {
        double scale = Math.Min((double)bounds.Width / source.Width, (double)bounds.Height / source.Height);
        return new((int)Math.Round(source.Width * scale), (int)Math.Round(source.Height * scale));
    }

    private static string DisplayNumber(Screen screen) => screen.DeviceName.Split("DISPLAY")[^1];

    private static Size ParseSize(string value)
    {
        var parts = value.Split('x');
        if (parts.Length != 2 || !int.TryParse(parts[0], out int width) || !int.TryParse(parts[1], out int height) || width < 1 || height < 1)
            throw new ArgumentException("Enter a positive --size as widthxheight.");
        return new(width, height);
    }

    private static Size DefaultSize(Screen output, Screen source)
    {
        int steps = new[]
        {
            (int)(output.Bounds.Width * 32.0 / 65.0) / 16,
            output.Bounds.Height / 9,
            source.Bounds.Width / 16,
            source.Bounds.Height / 9
        }.Min();
        return new(16 * steps, 9 * steps);
    }

    private static Rectangle Centered(Size size, Rectangle bounds)
    {
        if (size.Width < 1 || size.Height < 1 || size.Width > bounds.Width || size.Height > bounds.Height)
            throw new ArgumentException($"{size.Width} × {size.Height} does not fit in {bounds.Width} × {bounds.Height}.");
        return new(bounds.Left + (bounds.Width - size.Width) / 2, bounds.Top + (bounds.Height - size.Height) / 2, size.Width, size.Height);
    }
}

internal sealed record PaneLayout(Screen Screen, Rectangle Destination, Rectangle Source)
{
    public bool Scales => Destination.Size != Source.Size;

    public Point SourcePoint(Point position) => new(
        Source.X + (int)(((long)(position.X - Destination.X) * 2 + 1) * Source.Width / (2L * Destination.Width)),
        Source.Y + (int)(((long)(position.Y - Destination.Y) * 2 + 1) * Source.Height / (2L * Destination.Height)));
}

internal sealed class DemoWindow : Form
{
    private readonly System.Windows.Forms.Timer timer = new() { Interval = 40 };
    private readonly int index;
    private readonly Rectangle area;
    private readonly bool interactive;
    private int frame;
    private int clicks;

    public DemoWindow(PaneLayout pane, int index, bool interactive)
    {
        this.index = index;
        this.interactive = interactive;
        var bounds = pane.Screen.Bounds;
        area = new(pane.Source.X - bounds.X, pane.Source.Y - bounds.Y, pane.Source.Width, pane.Source.Height);
        Text = $"VRM demo pane {index + 1}";
        FormBorderStyle = FormBorderStyle.None;
        StartPosition = FormStartPosition.Manual;
        Bounds = bounds;
        DoubleBuffered = true;
        if (interactive)
        {
            var editor = new TextBox
            {
                Multiline = true,
                ScrollBars = ScrollBars.Vertical,
                Location = new Point(area.Left + 24, area.Top + 135),
                Size = new Size(Math.Min(area.Width - 48, 620), Math.Min(area.Height - 160, 410)),
                Font = new Font(SystemFonts.MessageBoxFont!.FontFamily, 13),
                Text = "Click here to type. Scroll to see more lines." + Environment.NewLine + Environment.NewLine +
                    string.Join(Environment.NewLine, Enumerable.Range(1, 36).Select(line => $"Display {index + 1}, line {line}"))
            };
            editor.TextChanged += (_, _) => Console.WriteLine($"Demo pane {index + 1} editor changed.");
            editor.MouseWheel += (_, e) => Console.WriteLine($"Demo pane {index + 1} editor received wheel delta {e.Delta}.");
            Controls.Add(editor);
        }
        if (!interactive)
        {
            timer.Tick += (_, _) => { frame++; Invalidate(); };
            timer.Start();
        }
    }

    protected override void OnMouseClick(MouseEventArgs e)
    {
        clicks++;
        if (interactive)
            Invalidate(new Rectangle(area.Left + 30, area.Top + 76, area.Width - 60, 38));
        Console.WriteLine($"Demo pane {index + 1} received click {clicks} at {{X={e.X - area.X},Y={e.Y - area.Y}}}.");
    }

    protected override void OnMouseWheel(MouseEventArgs e) =>
        Console.WriteLine($"Demo pane {index + 1} received wheel delta {e.Delta}.");

    protected override void OnKeyDown(KeyEventArgs e) =>
        Console.WriteLine($"Demo pane {index + 1} received {e.KeyCode}.");

    protected override void OnPaint(PaintEventArgs e)
    {
        var graphics = e.Graphics;
        graphics.Clear(interactive ? Color.FromArgb(32, 32, 32) : index switch
        {
            0 => Color.FromArgb(18, 30, 48),
            1 => Color.FromArgb(38, 22, 46),
            _ => Color.FromArgb(18, 40, 42)
        });
        graphics.TranslateTransform(area.X, area.Y);
        graphics.FillRectangle(Brushes.Red, 0, 0, 16, 16);
        graphics.FillRectangle(Brushes.Lime, area.Width - 16, 0, 16, 16);
        graphics.FillRectangle(Brushes.Blue, 0, area.Height - 16, 16, 16);
        graphics.FillRectangle(Brushes.Yellow, area.Width - 16, area.Height - 16, 16, 16);
        graphics.FillRectangle(Brushes.Black, 32, 32, 96, 32);
        for (int x = 32; x < 128; x += 2)
            graphics.FillRectangle(Brushes.White, x, 32, 1, 32);
        var caption = interactive ? $"Virtual display {index + 1}" : $"Source {index + 1}   Frame {frame}";
        graphics.DrawString($"{caption}   Clicks {clicks}", Font, Brushes.White, 32, 80);
        if (!interactive)
            graphics.FillRectangle(Brushes.White, 32 + frame % Math.Max(1, area.Width - 64), 106, 8, 8);
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing)
            timer.Dispose();
        base.Dispose(disposing);
    }
}
