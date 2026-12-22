using System.Diagnostics;
using System.Runtime.InteropServices;
using Vortice.Direct3D;
using Vortice.Direct3D11;
using Vortice.DXGI;
using Vrm;

internal static class Program
{
    internal sealed class SourceWindow : Form
    {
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
    }

    [STAThread]
    private static void Main(string[] args)
    {
        RecoveryChecks.Run();
        if (args.SequenceEqual(["--recovery-only"])) return;
        Application.SetHighDpiMode(HighDpiMode.PerMonitorV2);
        using var factory = DXGI.CreateDXGIFactory1<IDXGIFactory2>();
        factory.EnumAdapters1(0, out var adapter).CheckError();
        using var ownedAdapter = adapter;
        Console.WriteLine(adapter.Description1.Description);
        D3D11.D3D11CreateDevice(adapter, DriverType.Unknown, DeviceCreationFlags.BgraSupport,
            [FeatureLevel.Level_11_0], out ID3D11Device device, out ID3D11DeviceContext context).CheckError();
        using var ownedDevice = device;
        using var ownedContext = context;
        if (args.SequenceEqual(["--tracked-texture"]))
        {
            TrackedTextureChecks.Run(device, context);
            return;
        }
        if (args.FirstOrDefault() == "--monitor-device-removal")
        {
            DeviceRemovalChecks.Run(factory, adapter, device, context, args[1..]);
            return;
        }
        DeviceRemovalChecks.Run(factory, adapter, device, context);
        if (args.SequenceEqual(["--device-removal"])) return;
        using var captureDevice = CaptureInterop.CreateWinRtDevice(device);
        using var capture = new WallpaperWindow(null, captureDevice, device, () => { });
        for (int cycle = 0; cycle < 3; cycle++)
        {
            using var form = new SourceWindow
            {
                StartPosition = FormStartPosition.Manual, FormBorderStyle = FormBorderStyle.None,
                ShowInTaskbar = false, BackColor = Color.Crimson, ClientSize = new Size(160, 120),
                Location = new Point(SystemInformation.VirtualScreen.Left - 1024, SystemInformation.VirtualScreen.Top)
            };
            form.Show();
            nint source = form.Handle;
            int attempt = 0;
            var failure = ProjectionRecovery.Run(CancellationToken.None, () => 0, (_, firstPresent) =>
            {
                attempt++;
                if (attempt > 1)
                {
                    capture.Dispose();
                    context.ClearState();
                    context.Flush();
                }
                using var chain = factory.CreateSwapChainForHwnd(device, source, new SwapChainDescription1
                {
                    Width = 160, Height = 120, Format = Format.B8G8R8A8_UNorm,
                    SampleDescription = new(1, 0), BufferUsage = Usage.RenderTargetOutput,
                    BufferCount = 2, SwapEffect = SwapEffect.FlipDiscard
                });
                VerifyFrame(attempt == 1 ? form.BackColor : Color.Gold, form.ClientSize);
                firstPresent();
                if (cycle == 0 && attempt == 1)
                {
                    // DXGI requires all back-buffer references to be released before ResizeBuffers.
                    using var outstanding = chain.GetBuffer<ID3D11Texture2D>(0);
                    var result = chain.ResizeBuffers(2, 160, 120, Format.Unknown, SwapChainFlags.None);
                    if (result.Code != unchecked((int)0x887A0001))
                        throw new InvalidOperationException($"Expected DXGI_ERROR_INVALID_CALL, received {result}.");
                    result.CheckError();
                }
                foreach (var (size, color) in new[] { (new Size(240, 180), Color.ForestGreen), (new Size(96, 72), Color.RoyalBlue) })
                {
                    form.ClientSize = size;
                    form.BackColor = color;
                    chain.ResizeBuffers(2, (uint)size.Width, (uint)size.Height, Format.Unknown, SwapChainFlags.None).CheckError();
                    VerifyFrame(color, size);
                }
                void VerifyFrame(Color color, Size size)
                {
                    using var buffer = chain.GetBuffer<ID3D11Texture2D>(0);
                    using var target = device.CreateRenderTargetView(buffer);
                    string last = "no texture";
                    Until(() =>
                    {
                        context.ClearRenderTargetView(target, new(color.R / 255f, color.G / 255f, color.B / 255f, 1f));
                        chain.Present(0, PresentFlags.None).CheckError();
                        if (capture.View == null || capture.Timestamp == null) return false;
                        using var resource = capture.View.Resource;
                        using var texture = resource.QueryInterface<ID3D11Texture2D>();
                        var desc = texture.Description;
                        last = $"texture {desc.Width}x{desc.Height}";
                        if (desc.Width != size.Width || desc.Height != size.Height) return false;
                        desc.Usage = ResourceUsage.Staging;
                        desc.CPUAccessFlags = CpuAccessFlags.Read;
                        desc.BindFlags = BindFlags.None;
                        using var staging = device.CreateTexture2D(desc);
                        context.CopyResource(staging, texture);
                        var mapped = context.Map(staging, 0, MapMode.Read);
                        try
                        {
                            int offset = (size.Height / 2) * (int)mapped.RowPitch + (size.Width / 2) * 4;
                            int pixel = Marshal.ReadInt32(mapped.DataPointer, offset) & 0xffffff;
                            last += $" pixel {pixel:X6}";
                            return pixel == (color.ToArgb() & 0xffffff);
                        }
                        finally { context.Unmap(staging, 0); }
                    }, $"observe {color.Name} at {size.Width}x{size.Height}", () => last);
                }
            });
            if (failure != null || attempt != (cycle == 0 ? 2 : 1))
                throw new InvalidOperationException($"Swap chain recovery took {attempt} attempts. {failure}");
            form.Close();
            Until(() => capture.View == null && capture.Timestamp == null, "remove closed source");
            capture.Update(context, true, 0);
            Console.WriteLine($"Capture, grow, shrink and close passed (cycle {cycle + 1}).");

            void Until(Func<bool> ready, string operation, Func<string>? details = null)
            {
                var timer = Stopwatch.StartNew();
                while (timer.Elapsed < TimeSpan.FromSeconds(5))
                {
                    Application.DoEvents();
                    capture.Update(context, true, source);
                    if (ready()) return;
                    Thread.Sleep(5);
                }
                throw new TimeoutException($"Timed out waiting to {operation}. {details?.Invoke()}");
            }
        }
    }
}
