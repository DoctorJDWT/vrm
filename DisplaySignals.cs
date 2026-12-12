using System.Runtime.InteropServices;

namespace Vrm;

internal static class DisplaySignals
{
    private const uint ActivePathsOnly = 2;
    private const int InsufficientBuffer = 122;
    internal sealed record Signal(string? MonitorName, string Timing, double? RefreshHz,
        bool AdvancedColorEnabled, float SdrWhiteScale, long TargetAdapter, uint TargetId, int ColorQueryResult);

    public static Dictionary<string, Signal> Read()
    {
        var signals = new Dictionary<string, Signal>(StringComparer.OrdinalIgnoreCase);
        for (int attempt = 0; attempt < 3; attempt++)
        {
            if (GetDisplayConfigBufferSizes(ActivePathsOnly, out uint pathCount, out uint modeCount) != 0)
                return signals;
            var paths = new DisplayPath[pathCount];
            var modes = new DisplayMode[modeCount];
            int result = QueryDisplayConfig(ActivePathsOnly, ref pathCount, paths, ref modeCount, modes, 0);
            if (result == InsufficientBuffer)
                continue;
            if (result != 0)
                return signals;

            foreach (var path in paths.AsSpan(0, (int)pathCount))
            {
                if (path.TargetModeIndex >= modeCount || modes[path.TargetModeIndex].Type != 2)
                    continue;
                var name = new SourceName
                {
                    Type = 1,
                    Size = (uint)Marshal.SizeOf<SourceName>(),
                    Adapter = path.SourceAdapter,
                    Id = path.SourceId
                };
                if (GetSourceName(ref name) != 0)
                    continue;

                var target = new TargetName
                {
                    Type = 2,
                    Size = (uint)Marshal.SizeOf<TargetName>(),
                    Adapter = path.TargetAdapter,
                    Id = path.TargetId
                };
                string? monitorName = GetTargetName(ref target) == 0 && !string.IsNullOrWhiteSpace(target.MonitorName)
                    ? target.MonitorName
                    : null;
                var mode = modes[path.TargetModeIndex];
                double? refreshHz = mode.VerticalFrequencyNumerator == 0 || mode.VerticalFrequencyDenominator == 0
                    ? null : (double)mode.VerticalFrequencyNumerator / mode.VerticalFrequencyDenominator;
                string refresh = refreshHz is double hz ? $" @ {hz:0.##} Hz" : "";
                var color = new AdvancedColorInfo
                {
                    Type = 9, Size = (uint)Marshal.SizeOf<AdvancedColorInfo>(),
                    Adapter = path.TargetAdapter, Id = path.TargetId
                };
                int colorResult = GetAdvancedColorInfo(ref color);
                bool advancedColor = colorResult == 0 && (color.Flags & 2) != 0;
                var white = new SdrWhiteLevel
                {
                    Type = 11, Size = (uint)Marshal.SizeOf<SdrWhiteLevel>(),
                    Adapter = path.TargetAdapter, Id = path.TargetId
                };
                // Windows reports SDR reference white in thousandths of scRGB white (80 nits).
                float whiteScale = advancedColor && GetSdrWhiteLevel(ref white) == 0 && white.Level > 0
                    ? white.Level / 1000f : 1f;
                signals[name.DeviceName] = new(monitorName, $"{mode.ActiveWidth} × {mode.ActiveHeight}{refresh}", refreshHz,
                    advancedColor, whiteScale, path.TargetAdapter, path.TargetId, colorResult);
            }
            return signals;
        }
        return signals;
    }

    public static bool EnsureSdr(IEnumerable<string> deviceNames, Dictionary<string, Signal> signals)
    {
        bool changed = false;
        foreach (string name in deviceNames.Distinct(StringComparer.OrdinalIgnoreCase))
        {
            if (!signals.TryGetValue(name, out var signal) || signal.ColorQueryResult != 0)
                throw new DisplayUnavailableException($"Cannot check the color mode of {name}.");
            if (!signal.AdvancedColorEnabled)
                continue;
            var request = new AdvancedColorState
            {
                Type = 10, Size = (uint)Marshal.SizeOf<AdvancedColorState>(),
                Adapter = signal.TargetAdapter, Id = signal.TargetId, Enabled = 0
            };
            int result = SetAdvancedColorState(ref request);
            if (result != 0)
                throw new DisplayUnavailableException($"Windows could not set {name} to SDR (error {result}).");
            Console.WriteLine($"Set virtual desktop {name} to SDR.");
            changed = true;
        }
        return changed;
    }

    [StructLayout(LayoutKind.Sequential, Pack = 4)]
    private struct AdvancedColorState
    {
        public uint Type, Size;
        public long Adapter;
        public uint Id, Enabled;
    }

    [DllImport("user32.dll", EntryPoint = "DisplayConfigSetDeviceInfo")]
    private static extern int SetAdvancedColorState(ref AdvancedColorState state);

    // Layouts from DISPLAYCONFIG_PATH_INFO and DISPLAYCONFIG_MODE_INFO in wingdi.h.
    [StructLayout(LayoutKind.Explicit, Size = 72)]
    private struct DisplayPath
    {
        [FieldOffset(0)] public long SourceAdapter;
        [FieldOffset(8)] public uint SourceId;
        [FieldOffset(20)] public long TargetAdapter;
        [FieldOffset(28)] public uint TargetId;
        [FieldOffset(32)] public uint TargetModeIndex;
    }

    [StructLayout(LayoutKind.Explicit, Size = 64)]
    private struct DisplayMode
    {
        [FieldOffset(0)] public uint Type;
        [FieldOffset(32)] public uint VerticalFrequencyNumerator;
        [FieldOffset(36)] public uint VerticalFrequencyDenominator;
        [FieldOffset(40)] public uint ActiveWidth;
        [FieldOffset(44)] public uint ActiveHeight;
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode, Pack = 4)]
    private struct SourceName
    {
        public uint Type, Size;
        public long Adapter;
        public uint Id;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 32)]
        public string DeviceName;
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode, Pack = 4)]
    private struct TargetName
    {
        public uint Type, Size;
        public long Adapter;
        public uint Id, Flags, Technology;
        public ushort ManufacturerId, ProductCode;
        public uint ConnectorInstance;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 64)]
        public string MonitorName;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 128)]
        public string MonitorPath;
    }

    [StructLayout(LayoutKind.Sequential, Pack = 4)]
    private struct AdvancedColorInfo
    {
        public uint Type, Size;
        public long Adapter;
        public uint Id, Flags, ColorEncoding, BitsPerChannel;
    }

    [StructLayout(LayoutKind.Sequential, Pack = 4)]
    private struct SdrWhiteLevel
    {
        public uint Type, Size;
        public long Adapter;
        public uint Id, Level;
    }

    [DllImport("user32.dll")]
    private static extern int GetDisplayConfigBufferSizes(uint flags, out uint pathCount, out uint modeCount);

    [DllImport("user32.dll")]
    private static extern int QueryDisplayConfig(uint flags, ref uint pathCount, [Out] DisplayPath[] paths, ref uint modeCount, [Out] DisplayMode[] modes, nint topology);

    [DllImport("user32.dll", EntryPoint = "DisplayConfigGetDeviceInfo")]
    private static extern int GetSourceName(ref SourceName name);

    [DllImport("user32.dll", EntryPoint = "DisplayConfigGetDeviceInfo")]
    private static extern int GetTargetName(ref TargetName name);
    [DllImport("user32.dll", EntryPoint = "DisplayConfigGetDeviceInfo")]
    private static extern int GetAdvancedColorInfo(ref AdvancedColorInfo info);
    [DllImport("user32.dll", EntryPoint = "DisplayConfigGetDeviceInfo")]
    private static extern int GetSdrWhiteLevel(ref SdrWhiteLevel level);
}
