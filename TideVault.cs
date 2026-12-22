using System.Numerics;
using Vortice.D3DCompiler;
using Vortice.Direct3D;
using Vortice.Direct3D11;
using Vortice.DXGI;
using Vortice.Mathematics;

namespace Vrm;

internal sealed class TideVault : IDisposable
{
    private readonly ID3D11VertexShader vertex;
    private readonly ID3D11PixelShader pixel;
    private readonly ID3D11Buffer parameters;
    private readonly ID3D11RenderTargetView target;
    private readonly Viewport viewport;
    private readonly Vector2 crop;
    public ID3D11Texture2D Texture { get; }
    public ID3D11ShaderResourceView View { get; }
    public Vector4? Viewer { get; private set; }

    public TideVault(ID3D11Device device, System.Drawing.Size output)
    {
        // Keep the 16:9 master framing on narrower or wider outputs by cropping about its center.
        float aspect = (float)output.Width / output.Height;
        crop = new(Math.Min(1, aspect * 9 / 16), Math.Min(1, 16 / (9 * aspect)));
        uint width = (uint)Math.Max(1, Math.Round(7680 * crop.X));
        uint height = (uint)Math.Max(1, Math.Round(4320 * crop.Y));
        viewport = new Viewport(0, 0, width, height);
        using var source = typeof(TideVault).Assembly.GetManifestResourceStream("TideVault.hlsl")!;
        using var reader = new StreamReader(source);
        string shader = reader.ReadToEnd();
        try
        {
            vertex = device.CreateVertexShader(Compiler.Compile(shader, "VS", "TideVault", "vs_5_0").Span);
            pixel = device.CreatePixelShader(Compiler.Compile(shader, "PS", "TideVault", "ps_5_0").Span);
            parameters = device.CreateBuffer(32, BindFlags.ConstantBuffer);
            Texture = device.CreateTexture2D(new Texture2DDescription
            {
                Width = width, Height = height, MipLevels = 1, ArraySize = 1,
                Format = Format.B8G8R8A8_UNorm, SampleDescription = new(1, 0),
                BindFlags = BindFlags.RenderTarget | BindFlags.ShaderResource
            });
            target = device.CreateRenderTargetView(Texture);
            View = device.CreateShaderResourceView(Texture);
        }
        catch
        {
            Dispose();
            throw;
        }
    }

    public unsafe void Render(ID3D11DeviceContext context, Vector4 viewer)
    {
        if (Viewer == viewer) return;
        Vector4* constants = stackalloc Vector4[2] { viewer, new(crop, 0, 0) };
        context.UpdateSubresource(parameters, 0, null, (nint)constants, 0, 0);
        context.OMSetRenderTargets(target);
        context.RSSetViewport(viewport);
        context.IASetInputLayout(null);
        context.IASetPrimitiveTopology(PrimitiveTopology.TriangleList);
        context.VSSetShader(vertex);
        context.PSSetShader(pixel);
        context.PSSetConstantBuffer(0, parameters);
        context.Draw(3, 0);
        context.OMSetRenderTargets((ID3D11RenderTargetView)null!);
        context.PSSetConstantBuffer(0, null!);
        Viewer = viewer;
    }

    public void Dispose()
    {
        View?.Dispose();
        target?.Dispose();
        Texture?.Dispose();
        parameters?.Dispose();
        pixel?.Dispose();
        vertex?.Dispose();
    }
}
