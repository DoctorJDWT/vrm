using System.Drawing.Imaging;
using System.Drawing.Text;
using Vortice.Direct3D11;
using Vortice.DXGI;

namespace Vrm;

internal sealed class PaneFrameCounter : IDisposable
{
    private const int Width = 192, Height = 28;
    private readonly Bitmap bitmap = new(Width, Height, PixelFormat.Format32bppPArgb);
    private readonly Graphics graphics;
    private readonly Font font = new(WorkspaceTheme.FontName, 18, FontStyle.Bold, GraphicsUnit.Pixel);
    private readonly ID3D11Texture2D texture;
    private readonly double? refresh;
    private TimeSpan? lastTimestamp;
    private int frames;
    public int TotalPresented { get; private set; }
    private int? displayedRate;
    private bool initialized;
    public ID3D11ShaderResourceView View { get; }

    public PaneFrameCounter(ID3D11Device device, double? refresh)
    {
        this.refresh = refresh;
        graphics = Graphics.FromImage(bitmap);
        graphics.TextRenderingHint = TextRenderingHint.AntiAliasGridFit;
        texture = device.CreateTexture2D(new Texture2DDescription
        {
            Width = Width, Height = Height, MipLevels = 1, ArraySize = 1,
            Format = Format.B8G8R8A8_UNorm, SampleDescription = new(1, 0),
            BindFlags = BindFlags.ShaderResource
        });
        View = device.CreateShaderResourceView(texture);
    }

    public void Presented(TimeSpan? timestamp)
    {
        if (timestamp.HasValue && timestamp != lastTimestamp)
        {
            frames++;
            TotalPresented++;
            lastTimestamp = timestamp;
        }
    }

    public bool Refresh(ID3D11DeviceContext context, double seconds, bool visible = true)
    {
        int? rounded = seconds > 0 ? (int)Math.Round(frames / seconds) : null;
        frames = 0;
        if (!visible || (initialized && rounded == displayedRate)) return false;
        string rate = rounded?.ToString() ?? "\u2026";
        string mode = refresh?.ToString("F0") ?? "?";
        string label = $"{rate} FPS / {mode} Hz";
        graphics.Clear(Color.Transparent);
        using var text = new SolidBrush(Color.FromArgb(235, Color.White));
        using var shadow = new SolidBrush(Color.FromArgb(210, Color.Black));
        using var format = StringFormat.GenericTypographic;
        format.Alignment = StringAlignment.Far;
        graphics.DrawString(label, font, shadow, Width - 2, 4, format);
        graphics.DrawString(label, font, text, Width - 3, 3, format);
        graphics.Flush();
        var data = bitmap.LockBits(new Rectangle(0, 0, Width, Height), ImageLockMode.ReadOnly, bitmap.PixelFormat);
        try { context.UpdateSubresource(texture, 0, null, data.Scan0, (uint)data.Stride, 0); }
        finally { bitmap.UnlockBits(data); }
        initialized = true;
        displayedRate = rounded;
        return true;
    }

    public void Dispose()
    {
        View.Dispose();
        texture.Dispose();
        graphics.Dispose();
        bitmap.Dispose();
        font.Dispose();
    }
}
