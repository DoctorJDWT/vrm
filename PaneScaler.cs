using Vortice.D3DCompiler;
using Vortice.Direct3D;
using Vortice.Direct3D11;
using Vortice.Mathematics;

namespace Vrm;

internal sealed class PaneScaler : IDisposable
{
    // The tracked pose stream uses the same layout in preview.py.
    public const int MaxTrackedVertices = 66;
    public const int TrackedVertexValues = 5;
    private const uint VertexStride = TrackedVertexValues * sizeof(float);
    public const int PoseValuesPerPane = MaxTrackedVertices * TrackedVertexValues;

    private const string Shader = """
        struct Vertex
        {
            float4 Position : SV_Position;
            float2 UV : TEXCOORD0;
            float2 Frame : TEXCOORD1;
            noperspective float2 Backdrop : TEXCOORD2;
        };
        Vertex VS(uint id : SV_VertexID)
        {
            Vertex vertex;
            vertex.UV = float2((id << 1) & 2, id & 2);
            vertex.Frame = vertex.UV;
            vertex.Position = float4(vertex.UV * float2(2, -2) + float2(-1, 1), 0, 1);
            vertex.Backdrop = vertex.UV;
            return vertex;
        }
        Texture2D image : register(t0);
        SamplerState linearSampler : register(s0);
        Vertex TrackedVS(float4 position : POSITION, float u : TEXCOORD0, uint id : SV_VertexID)
        {
            Vertex vertex;
            vertex.UV = float2(u, 1 - (id & 1));
            vertex.Frame = vertex.UV;
            float fit = position.z > 0 ? position.z : 1;
            vertex.UV = (vertex.UV - 0.5) * float2(max(1, 1/fit), max(1, fit)) + 0.5;
            vertex.Position = float4(position.xy, 0, position.w);
            vertex.Backdrop = position.xy / position.w * float2(.5,-.5) + .5;
            return vertex;
        }
        float4 GlassPS(Vertex v) : SV_Target
        {
            float2 scale = 1 / max(fwidth(v.Frame), 0.00001);
            float radius = min(18, min(scale.x,scale.y) * .06);
            float2 d = (abs(v.Frame - .5) - .5) * scale + radius;
            float edge = radius - length(max(d,0)) - min(max(d.x,d.y),0);
            float2 offset = fwidth(v.Backdrop) * (3 + 5 * exp(-abs(edge) / 7));
            float3 blur = image.Sample(linearSampler, v.Backdrop).rgb * .32;
            blur += .17 * (image.Sample(linearSampler, v.Backdrop + offset).rgb
                         + image.Sample(linearSampler, v.Backdrop - offset).rgb
                         + image.Sample(linearSampler, v.Backdrop + float2(offset.x,-offset.y)).rgb
                         + image.Sample(linearSampler, v.Backdrop + float2(-offset.x,offset.y)).rgb);
            float sheen = .08 * (1-v.Frame.y) + .045 * pow(saturate(1-v.Frame.x-v.Frame.y), 2);
            float3 glass = blur * .64 + float3(.16,.17,.18) + sheen;
            float rim = saturate(1.8-edge) * (.32 + .38 * (1-v.Frame.y));
            glass = lerp(glass, float3(.90,.94,.96), rim);
            float2 p = abs(v.Frame - .5) * scale;
            float arm = clamp(min(scale.x,scale.y)*.034, 9, 27);
            float crossDistance = min(max(p.x-arm,p.y-1.8), max(p.y-arm,p.x-1.8));
            return float4(lerp(glass, .94, saturate(.5-crossDistance)), saturate(edge+.5)*.92);
        }
        Texture2D badge : register(t1);
        float4 TrackedColor(Vertex vertex, float sdrWhiteScale)
        {
            // One output pixel of coverage on the frame only; desktop texels stay sharp.
            float2 d = min(vertex.Frame, 1 - vertex.Frame) / max(fwidth(vertex.Frame), 1e-7);
            float alpha = saturate(min(d.x,d.y) + 0.5);
            bool insideImage = all(vertex.UV >= 0) && all(vertex.UV <= 1);
            float3 desktop = insideImage ? image.Sample(linearSampler, vertex.UV).rgb : 0;
            if (sdrWhiteScale > 0 && insideImage)
            {
                // Capture is linear scRGB. Map SDR white to display white and encode for the SDR swap chain.
                desktop = max(0, desktop / sdrWhiteScale);
                desktop /= max(1, max(desktop.r, max(desktop.g, desktop.b)));
                desktop = lerp(1.055 * pow(desktop, 1.0 / 2.4) - .055,
                               12.92 * desktop, step(desktop, .0031308));
            }
            // Lay out the readout in the captured image, above its taskbar.
            // UV already includes the pane's perspective, curvature and letterboxing.
            uint imageWidth, imageHeight;
            image.GetDimensions(imageWidth, imageHeight);
            uint badgeWidth, badgeHeight;
            badge.GetDimensions(badgeWidth, badgeHeight);
            float2 imageSize = float2(imageWidth, imageHeight);
            // Use the native badge size when the desktop's short edge is 540 pixels.
            float2 badgeSize = float2(badgeWidth, badgeHeight) * (min(imageWidth, imageHeight) / 540.0);
            float2 fromBottomRight = (float2(.98, .94) - vertex.UV) * imageSize;
            if (all(fromBottomRight >= 0) && all(fromBottomRight < badgeSize))
            {
                float2 badgeUV = 1 - fromBottomRight / badgeSize;
                float4 overlay = badge.Sample(linearSampler, badgeUV);
                return float4(overlay.rgb + desktop * (1 - overlay.a), alpha);
            }
            return float4(desktop, alpha);
        }
        float4 TrackedPS(Vertex vertex) : SV_Target
        {
            return TrackedColor(vertex, 0);
        }
        #ifdef SDR_WHITE_SCALE
        float4 ScRgbTrackedPS(Vertex vertex) : SV_Target
        {
            return TrackedColor(vertex, SDR_WHITE_SCALE);
        }
        #endif
        float4 PS(Vertex vertex) : SV_Target
        {
            return float4(image.Sample(linearSampler, vertex.UV).rgb, 1);
        }
        float4 OverlayPS(Vertex vertex) : SV_Target
        {
            // Convert after filtering the premultiplied texture to keep the rounded edges clean.
            float4 overlay = image.Sample(linearSampler, vertex.UV);
            return float4(overlay.rgb / max(overlay.a, 1e-5), overlay.a);
        }
        """;

    private readonly ID3D11BlendState coverageBlend;
    private readonly ID3D11VertexShader vertex;
    private readonly ID3D11VertexShader trackedVertex;
    private readonly ID3D11Buffer corners;
    private readonly ID3D11InputLayout trackedLayout;
    private readonly ID3D11PixelShader trackedPixel;
    private readonly Dictionary<float, ID3D11PixelShader> scRgbShaders = [];
    private readonly ID3D11PixelShader glassPixel;
    private readonly ID3D11PixelShader pixel;
    private readonly ID3D11PixelShader overlayPixel;
    private readonly ID3D11SamplerState sampler;
    private readonly int poseValueCount;

    public PaneScaler(ID3D11Device device, int paneCount, IEnumerable<float>? whiteScales = null)
    {
        ArgumentOutOfRangeException.ThrowIfNegativeOrZero(paneCount);
        poseValueCount = checked(paneCount * PoseValuesPerPane);
        try
        {
            var vertexCode = Compiler.Compile(Shader, "VS", "PaneScaler", "vs_4_0");
            var pixelCode = Compiler.Compile(Shader, "PS", "PaneScaler", "ps_4_0");
            var overlayCode = Compiler.Compile(Shader, "OverlayPS", "PaneScaler", "ps_4_0");
            var trackedCode = Compiler.Compile(Shader, "TrackedVS", "PaneScaler", "vs_4_0");
            var trackedPixelCode = Compiler.Compile(Shader, "TrackedPS", "PaneScaler", "ps_4_0");
            coverageBlend = device.CreateBlendState(BlendDescription.NonPremultiplied);
            trackedPixel = device.CreatePixelShader(trackedPixelCode.Span);
            foreach (float scale in (whiteScales ?? []).Where(value => value > 0).Distinct())
            {
                string source = FormattableString.Invariant($"#define SDR_WHITE_SCALE {scale:R}\n") + Shader;
                scRgbShaders[scale] = device.CreatePixelShader(Compiler.Compile(source, "ScRgbTrackedPS", "PaneScaler", "ps_4_0").Span);
            }
            glassPixel = device.CreatePixelShader(Compiler.Compile(Shader, "GlassPS", "PaneScaler", "ps_4_0").Span);
            trackedVertex = device.CreateVertexShader(trackedCode.Span);
            corners = device.CreateBuffer(checked((uint)paneCount * MaxTrackedVertices * VertexStride), BindFlags.VertexBuffer);
            trackedLayout = device.CreateInputLayout(
                [new InputElementDescription("POSITION", 0, Vortice.DXGI.Format.R32G32B32A32_Float, 0, 0),
                 new InputElementDescription("TEXCOORD", 0, Vortice.DXGI.Format.R32_Float, 16, 0)],
                trackedCode.Span);
            vertex = device.CreateVertexShader(vertexCode.Span);
            pixel = device.CreatePixelShader(pixelCode.Span);
            overlayPixel = device.CreatePixelShader(overlayCode.Span);
            sampler = device.CreateSamplerState(SamplerDescription.LinearClamp);
        }
        catch
        {
            Dispose();
            throw;
        }
    }

    public unsafe void UploadPose(ID3D11DeviceContext context, float[] pose)
    {
        // UpdateSubresource reads the entire buffer even when the source array is shorter.
        ArgumentNullException.ThrowIfNull(pose);
        if (pose.Length != poseValueCount)
            throw new ArgumentException($"Expected {poseValueCount} pose values, received {pose.Length}.", nameof(pose));
        fixed (float* points = pose)
            context.UpdateSubresource(corners, 0, null, (nint)points, 0, 0);
    }

    public static bool IsCurved(float[] pose, int paneIndex)
    {
        // The second column is the right edge (u = 1) of a flat pane.
        return pose[paneIndex * PoseValuesPerPane + 2 * TrackedVertexValues + 4] < 1;
    }

    public void BeginTracked(ID3D11DeviceContext context, ID3D11RenderTargetView target, System.Drawing.Size size)
    {
        context.OMSetRenderTargets(target);
        context.RSSetViewport(new Viewport(0, 0, size.Width, size.Height));
        context.IASetInputLayout(trackedLayout);
        context.IASetVertexBuffer(0, corners, VertexStride);
        context.IASetPrimitiveTopology(PrimitiveTopology.TriangleStrip);
        context.VSSetShader(trackedVertex);
        context.PSSetShader(trackedPixel);
        context.PSSetSampler(0, sampler);
        context.OMSetBlendState(coverageBlend);
    }

    public void DrawTracked(ID3D11DeviceContext context, uint paneIndex, ID3D11ShaderResourceView image,
        ID3D11ShaderResourceView? badge, bool curved, float sdrWhiteScale = 0)
    {
        if (sdrWhiteScale > 0) context.PSSetShader(scRgbShaders[sdrWhiteScale]);
        context.PSSetShaderResource(0, image);
        context.PSSetShaderResource(1, badge!);
        context.Draw(curved ? MaxTrackedVertices : 4u, paneIndex * MaxTrackedVertices);
        if (sdrWhiteScale > 0) context.PSSetShader(trackedPixel);
    }

    public static void EndTracked(ID3D11DeviceContext context)
    {
        context.PSSetShaderResource(1, null!);
        context.PSSetShaderResource(0, null!);
        context.OMSetBlendState(null);
        context.OMSetRenderTargets((ID3D11RenderTargetView)null!);
    }

    public void DrawGlass(ID3D11DeviceContext context, uint pane, bool curved, ID3D11ShaderResourceView? backdrop)
    {
        context.PSSetShader(glassPixel);
        context.PSSetShaderResource(0, backdrop!);
        context.Draw(curved ? MaxTrackedVertices : 4u, pane * MaxTrackedVertices);
        context.PSSetShader(trackedPixel);
    }

    public void Draw(ID3D11DeviceContext context, ID3D11RenderTargetView target, ID3D11ShaderResourceView image,
        Rectangle area, bool overlay = false)
    {
        context.OMSetRenderTargets(target);
        context.RSSetViewport(new Viewport(area.X, area.Y, area.Width, area.Height));
        context.IASetInputLayout(null);
        context.IASetPrimitiveTopology(PrimitiveTopology.TriangleList);
        context.VSSetShader(vertex);
        context.PSSetShader(overlay ? overlayPixel : pixel);
        context.PSSetSampler(0, sampler);
        context.PSSetShaderResource(0, image);
        if (overlay) context.OMSetBlendState(coverageBlend);
        context.Draw(3, 0);
        if (overlay) context.OMSetBlendState(null);
        context.PSSetShaderResource(0, null!);
        context.OMSetRenderTargets((ID3D11RenderTargetView)null!);
    }

    public void Dispose()
    {
        coverageBlend?.Dispose();
        glassPixel?.Dispose();
        foreach (var shader in scRgbShaders.Values) shader.Dispose();
        trackedPixel?.Dispose();
        corners?.Dispose();
        trackedLayout?.Dispose();
        trackedVertex?.Dispose();
        sampler?.Dispose();
        overlayPixel?.Dispose();
        pixel?.Dispose();
        vertex?.Dispose();
    }
}
