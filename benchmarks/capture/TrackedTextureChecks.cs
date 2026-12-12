using System.Numerics;
using System.Runtime.InteropServices;
using Vortice.Direct3D11;
using Vortice.DXGI;
using Vrm;

internal static class TrackedTextureChecks
{
    internal static void Run(ID3D11Device device, ID3D11DeviceContext context)
    {
        const int textureSize = 256;
        var size = new Size(512, 512);
        using var image = device.CreateTexture2D(new Texture2DDescription
        {
            Width = textureSize, Height = textureSize, MipLevels = 1, ArraySize = 1,
            Format = Format.B8G8R8A8_UNorm, SampleDescription = new(1, 0), BindFlags = BindFlags.ShaderResource
        });
        // Encode the original texture's horizontal and vertical coordinates in red and green.
        var pixels = new uint[textureSize * textureSize];
        for (int y = 0; y < textureSize; y++)
            for (int x = 0; x < textureSize; x++)
                pixels[y * textureSize + x] = 0xff000080u | ((uint)x << 16) | ((uint)y << 8);
        var pinned = GCHandle.Alloc(pixels, GCHandleType.Pinned);
        try { context.UpdateSubresource(image, 0, null, pinned.AddrOfPinnedObject(), textureSize * 4, 0); }
        finally { pinned.Free(); }
        using var view = device.CreateShaderResourceView(image);
        // An asymmetric white F on transparency makes both glyph orientation and the
        // desktop showing through its gaps observable in the readback.
        const int badgeWidth = 192, badgeHeight = 28;
        var badgeDesc = image.Description;
        badgeDesc.Width = badgeWidth;
        badgeDesc.Height = badgeHeight;
        using var badge = device.CreateTexture2D(badgeDesc);
        var ink = new uint[badgeWidth * badgeHeight];
        for (int y = 0; y < badgeHeight; y++)
            for (int x = 0; x < badgeWidth; x++)
                if (x < 16 || y < 7 || (y is >= 12 and < 18 && x < 38))
                    ink[y * badgeWidth + x] = uint.MaxValue;
        var pinnedInk = GCHandle.Alloc(ink, GCHandleType.Pinned);
        try { context.UpdateSubresource(badge, 0, null, pinnedInk.AddrOfPinnedObject(), badgeWidth * 4, 0); }
        finally { pinnedInk.Free(); }
        using var badgeView = device.CreateShaderResourceView(badge);
        var description = new Texture2DDescription
        {
            Width = (uint)size.Width, Height = (uint)size.Height, MipLevels = 1, ArraySize = 1,
            Format = Format.B8G8R8A8_UNorm, SampleDescription = new(1, 0), BindFlags = BindFlags.RenderTarget
        };
        using var output = device.CreateTexture2D(description);
        using var target = device.CreateRenderTargetView(output);
        description.Usage = ResourceUsage.Staging;
        description.BindFlags = BindFlags.None;
        description.CPUAccessFlags = CpuAccessFlags.Read;
        using var staging = device.CreateTexture2D(description);
        using var scaler = new PaneScaler(device, 1, [1f, 3f]);

        // Use the same tracked vertex format and shaders as the live desktop projector.
        foreach (var (angle, pitch, roll, curved, fit, showBadge) in new[]
        {
            (0f, 0f, 0f, false, 1f, false), (35f, 0f, 0f, false, 1f, true),
            (-35f, 0f, 0f, false, 1f, true), (20f, -15f, 32f, false, .75f, true),
            (-20f, 15f, -32f, true, 1.25f, true)
        })
        {
            const float radians = MathF.PI / 180;
            var rotation = Quaternion.CreateFromYawPitchRoll(angle * radians, pitch * radians, roll * radians);
            Vector3 Position(float u, float v)
            {
                float x = u - .5f;
                var local = new Vector3(curved ? MathF.Sin(x) : x, (.5f - v) * fit,
                    curved ? MathF.Cos(x) - 1 : 0);
                return Vector3.Transform(local * 1.25f, rotation) + Vector3.UnitZ;
            }
            var pose = new float[PaneScaler.PoseValuesPerPane];
            int vertices = curved ? PaneScaler.MaxTrackedVertices : 4;
            for (int i = 0; i < vertices; i++)
            {
                float u = (i / 2) / (vertices / 2f - 1), v = 1 - (i & 1);
                var point = Position(u, v);
                int offset = i * PaneScaler.TrackedVertexValues;
                pose[offset] = point.X;
                pose[offset + 1] = point.Y;
                pose[offset + 2] = fit;
                pose[offset + 3] = point.Z;
                pose[offset + 4] = u;
            }
            if (angle == 0)
            {
                var floatDescription = image.Description;
                floatDescription.Width = floatDescription.Height = 1;
                floatDescription.Format = Format.R16G16B16A16_Float;
                floatDescription.BindFlags = BindFlags.RenderTarget | BindFlags.ShaderResource;
                using var source = device.CreateTexture2D(floatDescription);
                using var sourceTarget = device.CreateRenderTargetView(source);
                using var sourceView = device.CreateShaderResourceView(source);
                scaler.UploadPose(context, pose);
                foreach (float white in new[] { 1f, 3f })
                {
                    context.ClearRenderTargetView(sourceTarget, new(white, .75f * white, .18f * white, 1));
                    scaler.BeginTracked(context, target, size);
                    scaler.DrawTracked(context, 0, sourceView, null, false, white);
                    PaneScaler.EndTracked(context);
                    context.CopyResource(staging, output);
                    var sample = context.Map(staging, 0, MapMode.Read);
                    try
                    {
                        int pixel = Marshal.ReadInt32(sample.DataPointer, (int)sample.RowPitch * 256 + 256 * 4);
                        if (((pixel >> 16) & 255) != 255 || Math.Abs(((pixel >> 8) & 255) - 225) > 1 ||
                            Math.Abs((pixel & 255) - 118) > 1)
                            throw new InvalidOperationException($"scRGB reference white {white} produced {pixel:X8}.");
                    }
                    finally { context.Unmap(staging, 0); }
                }
            }
            context.ClearRenderTargetView(target, new(0, 0, 0, 1));
            scaler.UploadPose(context, pose);
            scaler.BeginTracked(context, target, size);
            scaler.DrawTracked(context, 0, view, showBadge ? badgeView : null, curved);
            PaneScaler.EndTracked(context);
            context.CopyResource(staging, output);
            var mapped = context.Map(staging, 0, MapMode.Read);
            try
            {
                int ReadDesktop(float u, float v)
                {
                    var point = Position(.5f + (u - .5f) * Math.Min(1, fit),
                        .5f + (v - .5f) / Math.Max(1, fit));
                    int x = (int)((point.X / point.Z + 1) * size.Width / 2);
                    int y = (int)((1 - point.Y / point.Z) * size.Height / 2);
                    if ((uint)x >= size.Width || (uint)y >= size.Height)
                        throw new InvalidOperationException($"Sample ({x}, {y}) is outside the render target.");
                    return Marshal.ReadInt32(mapped.DataPointer, (int)mapped.RowPitch * y + x * 4);
                }
                foreach (float u in new[] { .2f, .5f, .8f })
                foreach (float v in new[] { .2f, .5f, .8f })
                {
                    int pixel = ReadDesktop(u, v);
                    int red = (pixel >> 16) & 255, green = (pixel >> 8) & 255, blue = pixel & 255;
                    if (Math.Abs(red - u * 255) > 3 || Math.Abs(green - v * 255) > 3 || blue != 128)
                        throw new InvalidOperationException($"At {angle}°, ({u}, {v}) read RGB ({red}, {green}, {blue}).");
                }
                foreach (var (x, y, stroke) in new[] { (8, 23, true), (100, 3, true),
                    (30, 15, true), (100, 23, false) })
                {
                    int blue = ReadDesktop(.98f - (badgeWidth - x) / 540f,
                        .94f - (badgeHeight - y) / 540f) & 255;
                    if (Math.Abs(blue - (stroke && showBadge ? 255 : 128)) > 4)
                        throw new InvalidOperationException($"Readout glyph mismatch at ({x}, {y}), yaw {angle}, roll {roll}.");
                }
            }
            finally { context.Unmap(staging, 0); }
            Console.WriteLine($"Yaw {angle}°, pitch {pitch}°, roll {roll}°, curved {curved}: desktop and readout passed.");
        }
    }
}
