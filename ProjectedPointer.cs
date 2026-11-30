using System.ComponentModel;
using System.Runtime.InteropServices;

namespace Vrm;

internal sealed class ProjectedPointer(Rectangle output) : IDisposable
{
    private HookCallback? callback;
    private nint hook;

    public void Start()
    {
        callback = OnMouse;
        hook = SetWindowsHookEx(14, callback, GetModuleHandle(null), 0); // WH_MOUSE_LL
        if (hook == 0)
            throw new Win32Exception(Marshal.GetLastWin32Error(), "Windows could not keep the pointer on the physical display.");

        if (!output.Contains(Cursor.Position))
            DesktopInput.SetCursorPos(output.Left + output.Width / 2, output.Top + output.Height / 2);
    }

    private unsafe nint OnMouse(int code, nint message, nint data)
    {
        if (code >= 0)
        {
            var input = (MouseHookData*)data;
            // Routed desktop clicks temporarily move the cursor to the virtual home display.
            if ((input->Flags & 1) == 0 && !output.Contains(input->Position)) // LLMHF_INJECTED
            {
                var point = input->Position;
                var edge = new Point(Math.Clamp(point.X, output.Left, output.Right - 1),
                                     Math.Clamp(point.Y, output.Top, output.Bottom - 1));
                if (Cursor.Position != edge)
                    DesktopInput.SetCursorPos(edge.X, edge.Y);
                return 1;
            }
        }
        return CallNextHookEx(0, code, message, data);
    }

    public void Dispose()
    {
        if (hook == 0) return;
        UnhookWindowsHookEx(hook);
        hook = 0;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct MouseHookData
    {
        public Point Position;
        public uint MouseData, Flags;
    }

    private delegate nint HookCallback(int code, nint message, nint data);
    [DllImport("user32.dll", EntryPoint = "SetWindowsHookExW", SetLastError = true)]
    private static extern nint SetWindowsHookEx(int id, HookCallback callback, nint module, uint thread);
    [DllImport("user32.dll")]
    private static extern nint CallNextHookEx(nint hook, int code, nint message, nint data);
    [DllImport("user32.dll")]
    private static extern bool UnhookWindowsHookEx(nint hook);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
    private static extern nint GetModuleHandle(string? module);
}
