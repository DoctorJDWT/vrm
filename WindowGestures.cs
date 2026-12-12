using System.Diagnostics;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using Vortice.Direct3D11;
using Vortice.DXGI;

namespace Vrm;

internal enum HandPose { Lost, Point, Pinch, Closed, Open, Neutral }

internal sealed class WindowGestures
{
    public const int SampleMessage = 0x806c;
    public sealed record Pointer(Point Position, bool Engaged);

    private static readonly TimeSpan GrabHold = TimeSpan.FromMilliseconds(100);
    private static readonly TimeSpan SelectHold = TimeSpan.FromMilliseconds(320);
    private static readonly TimeSpan ResizeHold = TimeSpan.FromMilliseconds(420);
    private static readonly TimeSpan ResizeNeutralGrace = TimeSpan.FromMilliseconds(100);
    private Pointer? pointer;
    private HandPose candidate;
    private long candidateSince, lastSample, aimedSince;
    private long? lastResizeBeforeNeutral;
    private bool usedResizeGrace;
    private int aimedZone = -1, selectedZone = -1;
    private nint selection, aimedSource;
    private Point aim, grabOffset;
    private bool holding, resizeApplied, needsPoint = true;

    public Pointer? VisiblePointer => Volatile.Read(ref pointer);

    public bool Reset()
    {
        bool changed = pointer != null;
        Volatile.Write(ref pointer, null);
        aimedZone = selectedZone = -1;
        selection = aimedSource = 0;
        lastSample = 0;
        lastResizeBeforeNeutral = null;
        usedResizeGrace = false;
        candidate = HandPose.Lost;
        holding = resizeApplied = false;
        needsPoint = true;
        return changed;
    }

    public bool Update(HandPose pose, Point point, Size size, ProjectedWindows zones, long now)
    {
        if (pose is HandPose.Lost || zones.Hidden || size.Width <= 0 || size.Height <= 0)
            return Reset();
        bool changed = false;
        if (lastSample != 0 && Stopwatch.GetElapsedTime(lastSample, now).TotalSeconds > .3)
            changed = Reset();
        long previousSample = lastSample;
        lastSample = now;
        if (lastResizeBeforeNeutral is long beforeNeutral)
        {
            // Resume the same shape across one uncertain frame. Exclude the gap from its dwell.
            if (pose == candidate && Stopwatch.GetElapsedTime(beforeNeutral, now) <= ResizeNeutralGrace)
                candidateSince += now - beforeNeutral;
            else
            {
                candidate = HandPose.Neutral;
                candidateSince = previousSample;
            }
            lastResizeBeforeNeutral = null;
        }
        if (pose == HandPose.Neutral && candidate is (HandPose.Closed or HandPose.Open) &&
            !usedResizeGrace && !holding && !resizeApplied && selection != 0 &&
            Stopwatch.GetElapsedTime(candidateSince, previousSample) >= ResizeNeutralGrace)
        {
            usedResizeGrace = true;
            lastResizeBeforeNeutral = previousSample;
            return changed;
        }
        if (pose != candidate)
        {
            candidate = pose;
            candidateSince = now;
            resizeApplied = false;
            usedResizeGrace = false;
        }
        if (selection != 0 && (selectedZone == zones.MainZone || zones.Source(selectedZone) != selection))
        {
            selection = 0;
            holding = false;
            needsPoint = true;
        }

        var heldFor = Stopwatch.GetElapsedTime(candidateSince, now);
        switch (pose)
        {
            case HandPose.Point:
                if (holding)
                {
                    if (heldFor < GrabHold)
                        return changed;
                    // Drop at the last held position. Extending the finger to
                    // release it shifts the fingertip even with a stationary hand.
                    int destination = zones.Hit(aim, size, fullZone: true).Zone;
                    if (destination >= 0 && destination != selectedZone)
                    {
                        zones.MoveGesture(selectedZone, destination, selection);
                        selection = 0;
                    }
                    holding = false;
                }
                aim = VisiblePointer == null || needsPoint ? point : Smooth(aim, point, .30f);
                needsPoint = false;
                int hit = zones.Hit(aim, size).Zone;
                nint hovered = hit >= 0 && hit != zones.MainZone ? zones.Source(hit) : 0;
                if (hit != aimedZone || hovered != aimedSource)
                {
                    aimedZone = hit;
                    aimedSource = hovered;
                    aimedSince = now;
                }
                if (hovered != 0 && heldFor >= SelectHold &&
                    Stopwatch.GetElapsedTime(aimedSince, now) >= SelectHold)
                {
                    selectedZone = hit;
                    selection = hovered;
                }
                return Publish(aim, hovered != 0 && selection == hovered) || changed;

            case HandPose.Pinch:
                if (needsPoint)
                    return changed;
                if (!holding)
                {
                    if (heldFor < GrabHold || selection == 0 || selectedZone != aimedZone)
                        return changed;
                    grabOffset = new Point(aim.X - point.X, aim.Y - point.Y);
                    holding = true;
                }
                var target = new Point(Math.Clamp(point.X + grabOffset.X, 0, size.Width - 1),
                                       Math.Clamp(point.Y + grabOffset.Y, 0, size.Height - 1));
                aim = Smooth(aim, target, .55f);
                return Publish(aim, true) || changed;

            case HandPose.Closed:
            case HandPose.Open:
                if (heldFor < ResizeHold)
                    return changed;
                if (holding)
                {
                    holding = false;
                    needsPoint = true;
                    resizeApplied = true;
                    return Publish(null) || changed;
                }
                if (selection == 0 || resizeApplied || needsPoint)
                    return changed;
                resizeApplied = true;
                return zones.ResizeGesture(selectedZone, pose == HandPose.Open ? 1f : .5f) || changed;

            default:
                // Ignore momentary intermediate poses while closing or opening the hand.
                if (heldFor >= TimeSpan.FromMilliseconds(220))
                    return Reset() || changed;
                return changed;
        }
    }

    private static Point Smooth(Point from, Point to, float amount) => new(
        from.X + (int)MathF.Round((to.X - from.X) * amount),
        from.Y + (int)MathF.Round((to.Y - from.Y) * amount));

    private bool Publish(Pointer? next)
    {
        if (next == pointer)
            return false;
        Volatile.Write(ref pointer, next);
        return true;
    }

    private bool Publish(Point position, bool engaged)
    {
        if (pointer is { } current && current.Position == position && current.Engaged == engaged)
            return false;
        return Publish(new Pointer(position, engaged));
    }
}

internal sealed class HandPointerSprite : IDisposable
{
    private const int Side = 24;
    private ID3D11ShaderResourceView? aiming, engaged;

    public void Draw(ID3D11Device device, ID3D11DeviceContext context, PaneScaler scaler,
        ID3D11RenderTargetView target, WindowGestures.Pointer pointer, Size output)
    {
        var view = pointer.Engaged
            ? engaged ??= Create(device, Color.FromArgb(112, 232, 255))
            : aiming ??= Create(device, Color.White);
        int size = Math.Clamp(output.Height / 75, 12, 36);
        var bounds = new Rectangle(pointer.Position.X - size / 2, pointer.Position.Y - size / 2, size, size);
        scaler.Draw(context, target, view, bounds, overlay: true);
    }

    private static ID3D11ShaderResourceView Create(ID3D11Device device, Color color)
    {
        var bounds = new Rectangle(0, 0, Side, Side);
        using var bitmap = new Bitmap(Side, Side, PixelFormat.Format32bppPArgb);
        using var graphics = Graphics.FromImage(bitmap);
        using var fill = new SolidBrush(color);
        graphics.SmoothingMode = SmoothingMode.AntiAlias;
        graphics.FillEllipse(Brushes.Black, 1, 1, 22, 22);
        graphics.FillEllipse(fill, 4, 4, 16, 16);
        var data = bitmap.LockBits(bounds, ImageLockMode.ReadOnly, PixelFormat.Format32bppPArgb);
        try
        {
            using var texture = device.CreateTexture2D(new Texture2DDescription
            {
                Width = Side, Height = Side, MipLevels = 1, ArraySize = 1,
                Format = Format.B8G8R8A8_UNorm, SampleDescription = new(1, 0),
                Usage = ResourceUsage.Immutable, BindFlags = BindFlags.ShaderResource
            }, new SubresourceData(data.Scan0, (uint)data.Stride));
            return device.CreateShaderResourceView(texture);
        }
        finally { bitmap.UnlockBits(data); }
    }

    public void Dispose()
    {
        aiming?.Dispose();
        engaged?.Dispose();
    }
}
