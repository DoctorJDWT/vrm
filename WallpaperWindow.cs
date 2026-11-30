using System.Runtime.InteropServices;
using Vortice.Direct3D11;
using Vortice.DXGI;
using Windows.Graphics;
using Windows.Graphics.Capture;
using Windows.Graphics.DirectX;
using Windows.Graphics.DirectX.Direct3D11;

namespace Vrm;

internal sealed class WallpaperWindow(string? title, IDirect3DDevice captureDevice, ID3D11Device device, Action signal) : IDisposable
{
    private nint handle;
    private GraphicsCaptureItem? item;
    private SourceLifetime? lifetime;
    private Direct3D11CaptureFramePool? pool;
    private GraphicsCaptureSession? session;
    private ID3D11Texture2D? image;
    private SizeInt32 imageSize;
    public ID3D11ShaderResourceView? View { get; private set; }
    public TimeSpan? Timestamp { get; private set; }
    private int arrival;

    // A delayed callback from an old HWND must only close its own capture.
    private sealed class SourceLifetime(Action signal)
    {
        public volatile bool Closed;

        public void ItemClosed(GraphicsCaptureItem sender, object args)
        {
            Closed = true;
            signal();
        }
    }

    public bool Update(ID3D11DeviceContext context, bool checkWindow, nint sourceWindow = 0)
    {
        bool changed = false;
        try
        {
            if (lifetime?.Closed == true)
            {
                nint ended = handle;
                Dispose();
                if (title is null) handle = ended;
                changed = true;
            }
            if (checkWindow)
            {
                var hwnd = title is null ? sourceWindow : FindWindow(null, title);
                if (hwnd != handle)
                {
                    Dispose();
                    changed = true;
                    if (hwnd != 0)
                    {
                        item = CaptureInterop.ForWindow(hwnd);
                        lifetime = new SourceLifetime(signal);
                        item.Closed += lifetime.ItemClosed;
                        pool = Direct3D11CaptureFramePool.CreateFreeThreaded(captureDevice,
                            DirectXPixelFormat.B8G8R8A8UIntNormalized, 2, item.Size);
                        session = pool.CreateCaptureSession(item);
                        session.IsCursorCaptureEnabled = false;
                        if (OperatingSystem.IsWindowsVersionAtLeast(10, 0, 26100))
                            session.MinUpdateInterval = title is null ? TimeSpan.Zero : TimeSpan.FromSeconds(1.0 / 30);
                        pool.FrameArrived += FrameArrived;
                        session.StartCapture();
                        handle = hwnd;
                    }
                }
            }
            if (Interlocked.Exchange(ref arrival, 0) == 0) return changed;
            using var first = pool?.TryGetNextFrame();
            using var newer = first is null ? null : pool!.TryGetNextFrame();
            var frame = newer ?? first;
            if (frame == null) return changed;
            using var source = CaptureInterop.GetTexture(frame);
            var desc = source.Description;
            var contentSize = frame.ContentSize;
            if (desc.Width != contentSize.Width || desc.Height != contentSize.Height)
            {
                if (contentSize.Width > 0 && contentSize.Height > 0)
                    pool!.Recreate(captureDevice, DirectXPixelFormat.B8G8R8A8UIntNormalized, 2, contentSize);
                return changed;
            }
            if (image == null || imageSize.Width != contentSize.Width || imageSize.Height != contentSize.Height)
            {
                View?.Dispose();
                image?.Dispose();
                desc.BindFlags = BindFlags.ShaderResource;
                desc.MiscFlags = ResourceOptionFlags.None;
                desc.Usage = ResourceUsage.Default;
                desc.CPUAccessFlags = CpuAccessFlags.None;
                image = device.CreateTexture2D(desc);
                View = device.CreateShaderResourceView(image);
                imageSize = contentSize;
            }
            context.CopyResource(image, source);
            Timestamp = frame.SystemRelativeTime;
            return true;
        }
        catch (Exception error) when (device.DeviceRemovedReason.Success)
        {
            Console.Error.WriteLine($"Window capture: {error.Message}");
            Dispose();
            // Suppress repeated attempts against a closed or capture-protected HWND until reassignment.
            if (title is null) handle = sourceWindow;
            return true;
        }
    }

    private void FrameArrived(Direct3D11CaptureFramePool sender, object args)
    {
        if (Interlocked.Exchange(ref arrival, 1) == 0)
            signal();
    }

    public void Dispose()
    {
        if (item != null && lifetime != null) item.Closed -= lifetime.ItemClosed;
        if (pool != null) pool.FrameArrived -= FrameArrived;
        session?.Dispose();
        pool?.Dispose();
        View?.Dispose();
        image?.Dispose();
        session = null;
        pool = null;
        View = null;
        image = null;
        item = null;
        lifetime = null;
        Volatile.Write(ref arrival, 0);
        Timestamp = null;
        handle = 0;
    }

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern nint FindWindow(string? windowClass, string title);
}
