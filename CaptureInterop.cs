using System.Runtime.InteropServices;
using Vortice.Direct3D11;
using Vortice.DXGI;
using Windows.Graphics.Capture;
using Windows.Graphics.DirectX.Direct3D11;
using WinRT;

namespace Vrm;

internal static unsafe class CaptureInterop
{
    private static readonly Guid ItemInterop = new("3628E81B-3CAC-4C60-B7F4-23CE0E0C3356");
    private static readonly Guid CaptureItem = new("79C3F95B-31F7-4EC2-A464-632EF5D30760");
    private static readonly Guid SurfaceAccess = new("A9B3D012-3DF2-4EE3-B8D1-8695F457D3C1");
    private static readonly Guid CaptureFrame = new("FA50C623-38DA-4B32-ACF3-FA9734AD800E");
    private static readonly Guid Texture = new("6F15AAF2-D208-4E89-9AB4-489535D34F9C");

    public static GraphicsCaptureItem ForMonitor(Rectangle bounds)
    {
        nint monitor = MonitorFromPoint(new(bounds.Left + bounds.Width / 2, bounds.Top + bounds.Height / 2), 0);
        if (monitor == 0)
            throw new DisplayUnavailableException("Capture display is gone.");
        return CreateItem(monitor, 4);
    }

    public static GraphicsCaptureItem ForWindow(nint window) => CreateItem(window, 3);

    private static GraphicsCaptureItem CreateItem(nint handle, int method)
    {
        const string className = "Windows.Graphics.Capture.GraphicsCaptureItem";
        Marshal.ThrowExceptionForHR(WindowsCreateString(className, className.Length, out nint name));
        try
        {
            Marshal.ThrowExceptionForHR(RoGetActivationFactory(name, ItemInterop, out nint factory));
            try
            {
                var create = (delegate* unmanaged[Stdcall]<nint, nint, Guid*, nint*, int>)(*(nint**)factory)[method];
                Guid iid = CaptureItem;
                nint item = 0;
                Marshal.ThrowExceptionForHR(create(factory, handle, &iid, &item));
                try { return MarshalInspectable<GraphicsCaptureItem>.FromAbi(item); }
                finally { Marshal.Release(item); }
            }
            finally { Marshal.Release(factory); }
        }
        finally { WindowsDeleteString(name); }
    }

    public static IDirect3DDevice CreateWinRtDevice(ID3D11Device device)
    {
        using var dxgi = device.QueryInterface<IDXGIDevice>();
        Marshal.ThrowExceptionForHR(CreateDirect3D11DeviceFromDXGIDevice(dxgi.NativePointer, out nint inspectable));
        try { return MarshalInterface<IDirect3DDevice>.FromAbi(inspectable); }
        finally { Marshal.Release(inspectable); }
    }

    public static ID3D11Texture2D GetTexture(Direct3D11CaptureFrame frame)
    {
        // Read IDirect3D11CaptureFrame::get_Surface at the ABI boundary. The render
        // loop only needs the texture, so avoid projecting a surface wrapper per copy.
        var owner = ((IWinRTObject)frame).NativeObject;
        Marshal.ThrowExceptionForHR(Marshal.QueryInterface(owner.ThisPtr, in CaptureFrame, out nint capture));
        GC.KeepAlive(owner);
        nint pointer = 0;
        try
        {
            var getSurface = (delegate* unmanaged[Stdcall]<nint, nint*, int>)(*(nint**)capture)[6];
            Marshal.ThrowExceptionForHR(getSurface(capture, &pointer));
        }
        finally { Marshal.Release(capture); }
        try
        {
            Marshal.ThrowExceptionForHR(Marshal.QueryInterface(pointer, in SurfaceAccess, out nint access));
            try
            {
                var getInterface = (delegate* unmanaged[Stdcall]<nint, Guid*, nint*, int>)(*(nint**)access)[3];
                Guid iid = Texture;
                nint texture = 0;
                Marshal.ThrowExceptionForHR(getInterface(access, &iid, &texture));
                return new(texture);
            }
            finally { Marshal.Release(access); }
        }
        finally { Marshal.Release(pointer); }
    }

    [DllImport("user32.dll")]
    private static extern nint MonitorFromPoint(Point point, uint flags);

    [DllImport("combase.dll", CharSet = CharSet.Unicode)]
    private static extern int WindowsCreateString(string source, int length, out nint result);

    [DllImport("combase.dll")]
    private static extern int WindowsDeleteString(nint text);

    [DllImport("combase.dll")]
    private static extern int RoGetActivationFactory(nint classId, in Guid iid, out nint factory);

    [DllImport("d3d11.dll")]
    private static extern int CreateDirect3D11DeviceFromDXGIDevice(nint device, out nint graphicsDevice);
}

internal static class DesktopInput
{
    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    internal static extern bool RegisterHotKey(nint window, int id, uint modifiers, uint key);

    [DllImport("user32.dll")]
    internal static extern bool UnregisterHotKey(nint window, int id);

    [DllImport("user32.dll")]
    internal static extern bool SetCursorPos(int x, int y);

    [DllImport("user32.dll")]
    internal static extern bool ShowWindow(nint window, int command);

    [DllImport("user32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    internal static extern bool SetWindowDisplayAffinity(nint window, uint affinity);

    public static bool Click(Point point, MouseButtons button = MouseButtons.Left, Point? returnTo = null)
    {
        uint pressed = button == MouseButtons.Right ? 0x0008u : 0x0002u;
        var inputs = new Input[returnTo.HasValue ? 4 : 3];
        inputs[1].Mouse.Flags = pressed;
        inputs[2].Mouse.Flags = pressed << 1;
        return SendPointer(point, returnTo, inputs);
    }

    internal const uint ProjectedWheelTag = 0x56524d57;
    [DllImport("user32.dll")]
    internal static extern nint GetMessageExtraInfo();

    public static bool Scroll(Point point, int delta, Point? returnTo = null, bool horizontal = false, bool projected = false)
    {
        var inputs = new Input[returnTo.HasValue ? 3 : 2];
        inputs[1].Mouse = new()
        {
            Flags = horizontal ? 0x1000u : 0x0800u, Data = unchecked((uint)delta),
            ExtraInfo = projected ? ProjectedWheelTag : 0
        };
        return SendPointer(point, returnTo, inputs);
    }

    public static bool Gesture(Point start, Point end, MouseButtons button, Point? returnTo = null)
    {
        uint down = button == MouseButtons.Right ? 8u : button == MouseButtons.Middle ? 32u : 2u;
        var desktop = SystemInformation.VirtualScreen;
        var inputs = new Input[returnTo.HasValue ? 5 : 4];
        inputs[0].Mouse = MoveTo(start, desktop);
        inputs[1].Mouse.Flags = down;
        inputs[2].Mouse = MoveTo(end, desktop);
        inputs[3].Mouse.Flags = down << 1;
        if (returnTo is Point origin)
            inputs[4].Mouse = MoveTo(origin, desktop);
        return SendInput((uint)inputs.Length, inputs, Marshal.SizeOf<Input>()) == inputs.Length;
    }

    private static bool SendPointer(Point point, Point? returnTo, Input[] inputs)
    {
        if (!GetClipCursor(out var clip) || point.X < clip.Left || point.X >= clip.Right ||
            point.Y < clip.Top || point.Y >= clip.Bottom)
            return false;
        var desktop = SystemInformation.VirtualScreen;
        if (!desktop.Contains(point))
            return false;
        inputs[0].Mouse = MoveTo(point, desktop);
        if (returnTo is Point origin)
        {
            if (!desktop.Contains(origin))
                return false;
            inputs[^1].Mouse = MoveTo(origin, desktop);
        }
        return SendInput((uint)inputs.Length, inputs, Marshal.SizeOf<Input>()) == inputs.Length;
    }

    private static MouseInput MoveTo(Point point, Rectangle desktop) => new()
    {
        X = (int)(((long)(point.X - desktop.Left) * 2 + 1) * 32768 / desktop.Width),
        Y = (int)(((long)(point.Y - desktop.Top) * 2 + 1) * 32768 / desktop.Height),
        Flags = 0xE001 // MOVE | NOCOALESCE | VIRTUALDESK | ABSOLUTE
    };

    [DllImport("user32.dll")]
    private static extern uint SendInput(uint count, Input[] inputs, int size);

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool GetClipCursor(out DesktopRect bounds);

    public static Rectangle? ReadPointerClip() =>
        GetClipCursor(out var clip) ? Rectangle.FromLTRB(clip.Left, clip.Top, clip.Right, clip.Bottom) : null;

    public static bool SetPointerClip(Rectangle? bounds)
    {
        if (bounds is not Rectangle area)
            return ClipCursor(0);
        var rect = new DesktopRect { Left = area.Left, Top = area.Top, Right = area.Right, Bottom = area.Bottom };
        return ClipCursor(ref rect);
    }

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool ClipCursor(nint bounds);

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool ClipCursor(ref DesktopRect bounds);

    [StructLayout(LayoutKind.Sequential)]
    private struct DesktopRect
    {
        public int Left, Top, Right, Bottom;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct Input
    {
        public uint Type;
        public MouseInput Mouse;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct MouseInput
    {
        public int X, Y;
        public uint Data, Flags, Time;
        public nuint ExtraInfo;
    }
}
