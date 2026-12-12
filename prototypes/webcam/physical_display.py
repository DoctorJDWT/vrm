"""Physical active-image dimensions for the output hosting the projector."""
from dataclasses import dataclass, replace
from math import hypot, isfinite
import winreg

import pywintypes
import win32api

from recovery import monitor_id


@dataclass(frozen=True)
class PhysicalDisplay:
    identity: str
    name: str
    width_mm: float
    height_mm: float
    source: str

    @property
    def inches(self):
        return hypot(self.width_mm, self.height_mm) / 25.4

    def calibrated(self, inches):
        if type(inches) not in (int, float) or not isfinite(inches) or not 1 <= inches <= 500:
            raise ValueError("Enter the active screen diagonal in inches, from 1 to 500.")
        factor = inches / self.inches
        return replace(self, width_mm=self.width_mm*factor, height_mm=self.height_mm*factor, source="calibrated")

    def with_saved_calibration(self, diagonals):
        inches = diagonals.get(self.identity)
        if inches is not None:
            try:
                return self.calibrated(inches)
            except ValueError:
                pass
        return self


def edid_panel(data):
    if (not isinstance(data, (bytes, bytearray)) or len(data) < 128
            or data[:8] != bytes.fromhex("00 ff ff ff ff ff ff 00") or sum(data[:128]) % 256):
        raise ValueError("Invalid display identification")
    # The base block specifies the active image. Prefer more precise timing
    # millimeters only if they agree; TVs sometimes reuse timings from other sizes.
    width, height = data[21]*10, data[22]*10
    name = ""
    for i in range(54, 126, 18):
        descriptor = data[i:i+18]
        if descriptor[:5] == b"\0\0\0\xfc\0":
            name = descriptor[5:].decode("ascii", "ignore").strip("\0 \r\n")
        elif descriptor[:2] != b"\0\0":
            w = descriptor[12] + ((descriptor[14] & 0xf0) << 4)
            h = descriptor[13] + ((descriptor[14] & 0x0f) << 8)
            if w and h and (not (width and height) or (abs(w-width) <= 10 and abs(h-height) <= 10)):
                width, height = w, h
    return name, width, height


def detect(output, area, fallback_width):
    l, t, r, b = area
    width = fallback_width * 1000
    fallback = PhysicalDisplay(output, output, width, width*(b-t)/(r-l), "estimated")
    try:
        identity = monitor_id(output)
        _, model, instance, _ = identity.split("#")
        fallback = replace(fallback, identity=identity, name=model.upper())
        path = rf"SYSTEM\CurrentControlSet\Enum\DISPLAY\{model}\{instance}\Device Parameters"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
            name, width, height = edid_panel(winreg.QueryValueEx(key, "EDID")[0])
        fallback = replace(fallback, name=name or fallback.name)
        if width and height:
            if win32api.EnumDisplaySettings(output, -1).DisplayOrientation % 2:
                width, height = height, width
            return PhysicalDisplay(identity, fallback.name, width, height, "reported")
    except (OSError, ValueError, pywintypes.error):
        pass
    return fallback
