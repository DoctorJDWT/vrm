using System.Diagnostics;
using System.Runtime.InteropServices;
using Vortice.Direct3D;
using Vortice.Direct3D11;
using Vortice.Direct3D12;
using Vortice.DXGI;
using Vrm;
using Context11 = Vortice.Direct3D11.ID3D11DeviceContext;
using Device11 = Vortice.Direct3D11.ID3D11Device;

internal static class DeviceRemovalChecks
{
    internal static void Run(IDXGIFactory2 factory, IDXGIAdapter1 adapter, Device11 producer, Context11 draw,
        string[]? monitors = null)
    {
        const int count = 6;
        Screen[] screens = monitors?.Select(name => Screen.AllScreens.Single(s => s.DeviceName == name)).ToArray() ?? [];
        if (monitors != null && (screens.Length != 7 || screens.Distinct().Count() != 7))
            throw new ArgumentException("Specify the physical output followed by six distinct source displays.");
        var sources = new List<(Form Form, IDXGISwapChain1 Chain, ID3D11RenderTargetView Target)>();
        try
        {
            for (int i = 0; i < count; i++)
            {
                var form = new Program.SourceWindow
                {
                    FormBorderStyle = FormBorderStyle.None, ShowInTaskbar = false,
                    StartPosition = FormStartPosition.Manual, ClientSize = new Size(64, 64),
                    Location = new Point(SystemInformation.VirtualScreen.Left - 512, SystemInformation.VirtualScreen.Top)
                };
                if (screens.Length != 0)
                {
                    var bounds = screens[i + 1].Bounds;
                    form.Location = new Point(bounds.Left + bounds.Width / 3, bounds.Top + bounds.Height / 3);
                    form.TopMost = true;
                }
                form.Show();
                var chain = factory.CreateSwapChainForHwnd(producer, form.Handle, new SwapChainDescription1
                {
                    Width = 64, Height = 64, Format = Format.B8G8R8A8_UNorm, SampleDescription = new(1, 0),
                    BufferUsage = Usage.RenderTargetOutput, BufferCount = 2, SwapEffect = SwapEffect.FlipDiscard
                });
                using var buffer = chain.GetBuffer<ID3D11Texture2D>(0);
                sources.Add((form, chain, producer.CreateRenderTargetView(buffer)));
            }
            if (screens.Length != 0)
            {
                RunMonitorRenderer(screens, sources, producer, draw);
                return;
            }
            int attempts = 0;
            var failure = ProjectionRecovery.Run(default, () => 0, (displayChanged, ready) =>
            {
                attempts++;
                if (attempts > 2) throw new InvalidOperationException("Unexpected third device creation.");
                // Only this process's D3D12 device is removed. The native D3D11 sources keep running.
                using var d12 = D3D12.D3D12CreateDevice<ID3D12Device5>(adapter, FeatureLevel.Level_11_0);
                using var queue = d12.CreateCommandQueue(CommandListType.Direct);
                Vortice.Direct3D11on12.Apis.D3D11On12CreateDevice(d12, DeviceCreationFlags.BgraSupport,
                    [FeatureLevel.Level_11_0], [queue], 0, out var device, out var context, out _).CheckError();
                using var ownedDevice = device;
                using var ownedContext = context;
                using var winrt = CaptureInterop.CreateWinRtDevice(device);
                var captures = sources.Select(_ => new WallpaperWindow(null, winrt, device, () => {})).ToArray();
                try
                {
                    var verified = new bool[count];
                    var timer = Stopwatch.StartNew();
                    while (timer.Elapsed < TimeSpan.FromSeconds(8) && verified.Any(value => !value))
                    {
                        Application.DoEvents();
                        for (int i = 0; i < count; i++)
                        {
                            if (verified[i]) continue;
                            int red = 20 * (i + 1), green = 70 * attempts;
                            var (form, chain, target) = sources[i];
                            draw.ClearRenderTargetView(target, new(red / 255f, green / 255f, .0f, 1f));
                            chain.Present(0, PresentFlags.None).CheckError();
                            captures[i].Update(context, true, form.Handle);
                            if (captures[i].View is {} view)
                                verified[i] = Pixel(device, context, view) == ((red << 16) | (green << 8));
                        }
                        Thread.Sleep(5);
                    }
                    if (verified.Any(value => !value))
                        throw new InvalidOperationException($"Only {verified.Count(value => value)} of six panes returned fresh pixels on attempt {attempts}.");
                    ready();
                    Console.WriteLine($"Six distinct pane pixels verified on device {attempts}.");
                    if (attempts == 1)
                    {
                        d12.RemoveDevice();
                        // Submit work to propagate the D3D12 device loss to the translation layer.
                        context.Flush();
                        if (!SpinWait.SpinUntil(() => device.DeviceRemovedReason.Failure, TimeSpan.FromSeconds(3)))
                            throw new InvalidOperationException("D3D11 did not report device removal.");
                        // Force a failing window reassignment while the device is lost. A protected or closed
                        // HWND on a healthy device stays local; a dead compositor must reach its owner.
                        try { captures[0].Update(context, true, new nint(-1)); }
                        catch (Exception error)
                        {
                            ProjectionRenderer.CheckDevice(device, error);
                            throw;
                        }
                        throw new InvalidOperationException("Window capture suppressed a failure on the removed device.");
                    }
                }
                finally
                {
                    foreach (var capture in captures) capture.Dispose();
                }
            });
            if (failure != null || attempts != 2)
                throw new InvalidOperationException($"Device removal recovery failed after {attempts} attempts. {failure}");
        }
        finally
        {
            foreach (var (form, chain, target) in sources)
            {
                target.Dispose();
                chain.Dispose();
                form.Dispose();
            }
        }
    }

    private static void RunMonitorRenderer(Screen[] screens,
        List<(Form Form, IDXGISwapChain1 Chain, ID3D11RenderTargetView Target)> sources, Device11 observer, Context11 context)
    {
        using var output = new Program.SourceWindow
        {
            FormBorderStyle = FormBorderStyle.None, ShowInTaskbar = false, StartPosition = FormStartPosition.Manual,
            ClientSize = new Size(sources.Count * 64, 64),
            Location = new Point(SystemInformation.VirtualScreen.Left - 1024, SystemInformation.VirtualScreen.Top)
        };
        output.Show();
        var layouts = sources.Select((source, i) => new PaneLayout(screens[i + 1], new Rectangle(i * 64, 0, 64, 64),
            source.Form.RectangleToScreen(source.Form.ClientRectangle))).ToArray();
        using var winrt = CaptureInterop.CreateWinRtDevice(observer);
        using var captured = new WallpaperWindow(null, winrt, observer, () => {});
        using var stop = new CancellationTokenSource(TimeSpan.FromSeconds(30));
        int attempts = 0, verified = 0;
        var failure = ProjectionRecovery.Run(stop.Token, () => 0, (displayChanged, ready) =>
        {
            if (++attempts > 2) throw new InvalidOperationException("Unexpected third renderer start.");
            for (int i = 0; i < sources.Count; i++)
            {
                var (_, chain, target) = sources[i];
                context.ClearRenderTargetView(target, new(20 * (i + 1) / 255f, 70 * attempts / 255f, 0, 1f));
                chain.Present(0, PresentFlags.None).CheckError();
            }
            ID3D12Device5? removable = null;
            try
            {
                using var renderer = new ProjectionRenderer(null, () => 0, 0);
                renderer.Run(output.Handle, output.ClientSize, screens[0].DeviceName, layouts, 0, stop.Token,
                    false, null, () => false, () => null, () => null, () => false, displayChanged, () =>
                    {
                        ready();
                        var timer = Stopwatch.StartNew();
                        int[] pixels = new int[sources.Count];
                        var expected = Enumerable.Range(1, sources.Count)
                            .Select(index => (20 * index << 16) | (70 * attempts << 8)).ToArray();
                        while (timer.Elapsed < TimeSpan.FromSeconds(5))
                        {
                            Application.DoEvents();
                            captured.Update(context, true, output.Handle);
                            if (captured.View is {} view)
                            {
                                for (int i = 0; i < pixels.Length; i++)
                                    pixels[i] = Pixel(observer, context, view, 64 * i + 32);
                                if (pixels.SequenceEqual(expected))
                                    break;
                            }
                            Thread.Sleep(10);
                        }
                        Console.WriteLine($"Renderer {attempts} output pixels: {string.Join(", ", pixels.Select(p => p.ToString("X6")))}.");
                        if (!pixels.SequenceEqual(expected))
                            throw new InvalidOperationException("Six-monitor output pixels did not match the current source generation.");
                        verified++;
                        if (removable != null) removable.RemoveDevice();
                        else stop.Cancel();
                    }, createDevice: attempts == 1 ? adapter =>
                    {
                        removable = D3D12.D3D12CreateDevice<ID3D12Device5>(adapter, FeatureLevel.Level_11_0);
                        using var queue = removable.CreateCommandQueue(CommandListType.Direct);
                        Vortice.Direct3D11on12.Apis.D3D11On12CreateDevice(removable, DeviceCreationFlags.BgraSupport,
                            [FeatureLevel.Level_11_0], [queue], 0, out var device, out var immediate, out _).CheckError();
                        return (device, immediate);
                    } : null);
            }
            finally { removable?.Dispose(); }
        });
        if (failure != null || verified != 2) throw new InvalidOperationException($"Six-monitor recovery failed. {failure}");
    }

    private static int Pixel(Device11 device, Context11 context, ID3D11ShaderResourceView view, int x = 32)
    {
        using var resource = view.Resource;
        using var texture = resource.QueryInterface<ID3D11Texture2D>();
        var desc = texture.Description;
        desc.Usage = ResourceUsage.Staging;
        desc.CPUAccessFlags = CpuAccessFlags.Read;
        desc.BindFlags = BindFlags.None;
        using var staging = device.CreateTexture2D(desc);
        context.CopyResource(staging, texture);
        var mapped = context.Map(staging, 0, MapMode.Read);
        try { return Marshal.ReadInt32(mapped.DataPointer, (int)mapped.RowPitch * 32 + x * 4) & 0xffffff; }
        finally { context.Unmap(staging, 0); }
    }
}
