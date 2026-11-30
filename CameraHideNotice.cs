using System.Drawing.Imaging;
using System.Drawing.Text;
using Vortice.Direct3D11;
using Vortice.DXGI;

namespace Vrm;

internal sealed class CameraHideNotice : IDisposable
{
    private const int Width = 430, Height = 88;
    private string? displayed;
    private ID3D11ShaderResourceView? view;

    public Rectangle Bounds(Size output)
    {
        float scale = Math.Min(output.Height / 1080f, output.Width / 640f);
        int width = Math.Max(1, (int)(Width * scale));
        int height = Math.Max(1, (int)(Height * scale));
        return new Rectangle((output.Width - width) / 2, output.Height - height - (int)(32 * scale), width, height);
    }

    public ID3D11ShaderResourceView GetView(ID3D11Device device, string hint)
    {
        if (view is not null && displayed == hint)
            return view;

        using var bitmap = new Bitmap(Width, Height, PixelFormat.Format32bppPArgb);
        using (var graphics = Graphics.FromImage(bitmap))
        using (var heading = new Font(WorkspaceTheme.FontName, 23, FontStyle.Bold, GraphicsUnit.Pixel))
        using (var body = new Font(WorkspaceTheme.FontName, 19, FontStyle.Regular, GraphicsUnit.Pixel))
        using (var text = new SolidBrush(WorkspaceTheme.Text))
        using (var instruction = new SolidBrush(SystemInformation.HighContrast ? WorkspaceTheme.Text : WorkspaceTheme.Accent))
        using (var format = StringFormat.GenericTypographic)
        {
            graphics.TextRenderingHint = TextRenderingHint.AntiAliasGridFit;
            WorkspaceTheme.DrawSurface(graphics, new Rectangle(0, 0, Width, Height), 19, WorkspaceTheme.Outline);
            graphics.DrawString("Monitors hidden", heading, text, 24, 16, format);
            graphics.DrawString(hint, body, instruction, 24, 49, format);
        }

        var data = bitmap.LockBits(new Rectangle(0, 0, Width, Height), ImageLockMode.ReadOnly, bitmap.PixelFormat);
        try
        {
            using var texture = device.CreateTexture2D(new Texture2DDescription
            {
                Width = Width, Height = Height, MipLevels = 1, ArraySize = 1,
                Format = Format.B8G8R8A8_UNorm, SampleDescription = new(1, 0),
                Usage = ResourceUsage.Immutable, BindFlags = BindFlags.ShaderResource
            }, new SubresourceData(data.Scan0, (uint)data.Stride));
            var next = device.CreateShaderResourceView(texture);
            view?.Dispose();
            view = next;
            displayed = hint;
            return view;
        }
        finally { bitmap.UnlockBits(data); }
    }

    public void Dispose() => view?.Dispose();
}
