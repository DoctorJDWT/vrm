using System.Diagnostics;
using System.IO.MemoryMappedFiles;
using System.Runtime.InteropServices;
using Vortice.Direct3D11;
using Vortice.DXGI;
using Box = Vortice.Mathematics.Box;

namespace Vrm;

// The verifier owns this mapping. Only sample the tagged zone midpoints while it is running.
internal sealed class ZoneFrameProbe : IDisposable
{
    private const int Header = 128, Capacity = 32768, Stride = 48;
    private readonly MemoryMappedFile mapping;
    private readonly MemoryMappedViewAccessor records;
    private readonly ID3D11Texture2D[] staging = new ID3D11Texture2D[4];
    private readonly Box[] points;
    private readonly long[] timestamps = new long[4];
    private int slot, written;
    public bool Active => records.ReadInt32(0) == 1;

    public static ZoneFrameProbe? Open(ID3D11Device device, Size output, int count)
    {
        MemoryMappedFile mapping;
        try { mapping = MemoryMappedFile.OpenExisting($@"Local\VRMZoneProbe-{Environment.ProcessId}"); }
        catch (FileNotFoundException) { return null; }
        using var header = mapping.CreateViewAccessor(0, Header);
        if (header.ReadInt32(0) != 1 || header.ReadInt32(4) != count)
        {
            mapping.Dispose();
            return null;
        }
        var points = new Box[count];
        for (int i = 0; i < count; i++)
        {
            int x = header.ReadInt32(16 + i * 8), y = header.ReadInt32(20 + i * 8);
            if ((uint)x >= output.Width || (uint)y >= output.Height) { mapping.Dispose(); return null; }
            points[i] = new Box(x, y, 0, x + 1, y + 1, 1);
        }
        return new ZoneFrameProbe(device, mapping, points);
    }

    private ZoneFrameProbe(ID3D11Device device, MemoryMappedFile mapping, Box[] points)
    {
        this.mapping = mapping;
        this.points = points;
        records = mapping.CreateViewAccessor(0, Header + Capacity * Stride);
        for (int i = 0; i < staging.Length; i++)
            staging[i] = device.CreateTexture2D(new Texture2DDescription
            {
                Width = (uint)points.Length,
                Height = 1,
                ArraySize = 1,
                MipLevels = 1,
                Format = Format.B8G8R8A8_UNorm,
                SampleDescription = new(1, 0),
                Usage = ResourceUsage.Staging,
                CPUAccessFlags = CpuAccessFlags.Read
            });
    }

    public void Sample(ID3D11DeviceContext context, ID3D11Texture2D frame)
    {
        if (timestamps[slot] != 0 && written < Capacity)
        {
            var status = context.Map(staging[slot], 0, MapMode.Read, Vortice.Direct3D11.MapFlags.DoNotWait, out var data);
            if (status == Vortice.DXGI.ResultCode.WasStillDrawing)
            {
                records.Write(12, records.ReadInt32(12) + 1);
                return;
            }
            status.CheckError();
            try
            {
                int offset = Header + Stride * written;
                records.Write(offset, timestamps[slot]);
                for (int i = 0; i < points.Length; i++)
                    records.Write(offset + 8 + i * 4, Marshal.ReadInt32(data.DataPointer, i * 4));
                records.Write(8, ++written);
            }
            finally { context.Unmap(staging[slot], 0); }
        }
        for (int i = 0; i < points.Length; i++)
            context.CopySubresourceRegion(staging[slot], 0, (uint)i, 0, 0, frame, 0, points[i]);
        timestamps[slot] = Stopwatch.GetTimestamp();
        slot = (slot + 1) % staging.Length;
    }

    public void Dispose()
    {
        foreach (var texture in staging) texture.Dispose();
        records.Dispose();
        mapping.Dispose();
    }
}
