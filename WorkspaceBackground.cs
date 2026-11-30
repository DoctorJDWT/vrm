using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using Vortice.Direct3D11;
using Vortice.DXGI;

namespace Vrm;

internal sealed class WorkspaceBackground : IDisposable
{
    private readonly string path = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
        "VRM", "background.png");
    private readonly CancellationTokenSource stop = new();
    private readonly Task loader;
    private readonly object gate = new();
    private ID3D11Texture2D? next, current;
    private ID3D11ShaderResourceView? view;
    private bool changed;

    public WorkspaceBackground(ID3D11Device device, Size size, Action signal)
    {
        loader = Task.Run(async () =>
        {
            DateTime? loaded = null;
            while (!stop.IsCancellationRequested)
            {
                try
                {
                    var file = new FileInfo(path);
                    DateTime? version = file.Exists ? file.LastWriteTimeUtc : null;
                    if (loaded != version)
                    {
                        var texture = version.HasValue ? Load(device, size) : null;
                        lock (gate)
                        {
                            next?.Dispose();
                            next = texture;
                            Volatile.Write(ref changed, true);
                        }
                        loaded = version;
                        signal();
                    }
                }
                catch (Exception error) { Console.Error.WriteLine($"Workspace background: {error.Message}"); }
                await Task.Delay(750, stop.Token).ConfigureAwait(false);
            }
        });
    }

    private ID3D11Texture2D Load(ID3D11Device device, Size size)
    {
        using var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read | FileShare.Delete);
        using var image = new Bitmap(stream);
        // GDI+ composites in premultiplied color. The black base makes the uploaded pixels opaque.
        using var bitmap = new Bitmap(size.Width, size.Height, PixelFormat.Format32bppPArgb);
        using (var graphics = Graphics.FromImage(bitmap))
        {
            graphics.Clear(Color.Black);
            graphics.InterpolationMode = InterpolationMode.HighQualityBicubic;
            float scale = Math.Max((float)size.Width / image.Width, (float)size.Height / image.Height);
            float w = image.Width * scale, h = image.Height * scale;
            graphics.DrawImage(image, (size.Width - w) / 2, (size.Height - h) / 2, w, h);
        }
        var data = bitmap.LockBits(new Rectangle(Point.Empty, size), ImageLockMode.ReadOnly, bitmap.PixelFormat);
        try
        {
            return device.CreateTexture2D(new Texture2DDescription
            {
                Width = (uint)size.Width, Height = (uint)size.Height, MipLevels = 1, ArraySize = 1,
                Format = Format.B8G8R8A8_UNorm, SampleDescription = new(1, 0), Usage = ResourceUsage.Immutable,
                BindFlags = BindFlags.ShaderResource
            }, new SubresourceData(data.Scan0, (uint)data.Stride));
        }
        finally { bitmap.UnlockBits(data); }
    }

    public bool Update()
    {
        if (!Volatile.Read(ref changed)) return false;
        lock (gate)
        {
            current?.Dispose();
            view?.Dispose();
            view = null;
            current = next;
            next = null;
            Volatile.Write(ref changed, false);
        }
        return true;
    }

    public ID3D11Texture2D? Texture => current;
    public ID3D11ShaderResourceView? View(ID3D11Device device) =>
        current == null ? null : view ??= device.CreateShaderResourceView(current);

    public void Dispose()
    {
        stop.Cancel();
        try { loader.GetAwaiter().GetResult(); }
        catch (OperationCanceledException) { }
        next?.Dispose();
        view?.Dispose();
        current?.Dispose();
        stop.Dispose();
    }
}
