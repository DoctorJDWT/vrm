using Vortice.Direct3D11;
using Box = Vortice.Mathematics.Box;

namespace Vrm;

internal static class WallpaperCoverage
{
    internal static Rectangle Interior(float[] pose, Size size)
    {
        Span<PointF> corners = stackalloc PointF[4];
        for (int vertex = 0; vertex < 4; vertex++)
        {
            int offset = vertex * PaneScaler.TrackedVertexValues;
            float depth = pose[offset + 3];
            if (!float.IsFinite(depth) || depth <= 0 || pose[offset + 4] != vertex / 2) return Rectangle.Empty;
            float horizontal = pose[offset] / depth, vertical = pose[offset + 1] / depth;
            if (!(Math.Abs(horizontal) <= 2 && Math.Abs(vertical) <= 2)) return Rectangle.Empty;
            corners[vertex] = new((1 + horizontal) * size.Width / 2, (1 - vertical) * size.Height / 2);
        }
        int left = Math.Max(0, (int)Math.Ceiling(Math.Max(corners[0].X, corners[1].X)) + 4);
        int right = Math.Min(size.Width, (int)Math.Floor(Math.Min(corners[2].X, corners[3].X)) - 4);
        int top = Math.Max(0, (int)Math.Ceiling(Math.Max(corners[1].Y, corners[3].Y)) + 4);
        int bottom = Math.Min(size.Height, (int)Math.Floor(Math.Min(corners[0].Y, corners[2].Y)) - 4);
        if (right - left < size.Width / 4 || bottom - top < size.Height / 4) return Rectangle.Empty;
        return Rectangle.FromLTRB(left, top, right, bottom);
    }

    internal static void CopyOutside(ID3D11DeviceContext context, ID3D11Texture2D target, ID3D11Texture2D picture,
        Size size, Rectangle area)
    {
        void Strip(int left, int top, int right, int bottom)
        {
            if (left < right && top < bottom)
                context.CopySubresourceRegion(target, 0, (uint)left, (uint)top, 0, picture, 0, new Box(left, top, 0, right, bottom, 1));
        }
        Strip(0, 0, size.Width, area.Top);
        Strip(0, area.Bottom, size.Width, size.Height);
        Strip(0, area.Top, area.Left, area.Bottom);
        Strip(area.Right, area.Top, size.Width, area.Bottom);
    }
}
