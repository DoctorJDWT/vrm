"""Session-local layout preview exchanged by the editor and the camera worker."""
import json
import mmap
import struct

import win32event

DRAFT_OFFSET = 36
HAND_OFFSET = 8192
HAND_SAMPLE = struct.Struct("<IIdddIdd")


class LayoutPreview:
    def __init__(self, name):
        self.buffer = mmap.mmap(-1, HAND_OFFSET + 8 + HAND_SAMPLE.size, tagname=name)
        self.changed = win32event.CreateEvent(None, False, False, name + "-changed")
        self.recenter = win32event.CreateEvent(None, False, False, name + "-recenter")
        self.lock = win32event.CreateMutex(None, False, name + "-lock")

    def close(self):
        self.buffer.close()
        self.lock.Close()
        self.changed.Close()
        self.recenter.Close()

    def publish_eye(self, eye):
        win32event.WaitForSingleObject(self.lock, win32event.INFINITE)
        try:
            struct.pack_into("<3d", self.buffer, 8, *eye)
        finally:
            win32event.ReleaseMutex(self.lock)

    def eye(self):
        win32event.WaitForSingleObject(self.lock, win32event.INFINITE)
        try:
            eye = struct.unpack_from("<3d", self.buffer, 8)
            return eye if eye[2] else (0, 0, .83)
        finally:
            win32event.ReleaseMutex(self.lock)

    def publish_presence(self, state):
        win32event.WaitForSingleObject(self.lock, win32event.INFINITE)
        try:
            struct.pack_into("<I", self.buffer, 32, state)
        finally:
            win32event.ReleaseMutex(self.lock)

    def presence(self):
        win32event.WaitForSingleObject(self.lock, win32event.INFINITE)
        try:
            return struct.unpack_from("<I", self.buffer, 32)[0]
        finally:
            win32event.ReleaseMutex(self.lock)

    def enable_hand(self, enabled):
        struct.pack_into("<I", self.buffer, HAND_OFFSET, enabled)

    def hand_enabled(self):
        return struct.unpack_from("<I", self.buffer, HAND_OFFSET)[0] != 0

    def publish_hand(self, status, gesture, x, y, stamp, side, aim):
        win32event.WaitForSingleObject(self.lock, win32event.INFINITE)
        try:
            HAND_SAMPLE.pack_into(self.buffer, HAND_OFFSET + 8, status, gesture, x, y, stamp,
                                  side, *(aim if aim is not None else (float("nan"), float("nan"))))
        finally:
            win32event.ReleaseMutex(self.lock)

    def hand(self):
        win32event.WaitForSingleObject(self.lock, win32event.INFINITE)
        try:
            return HAND_SAMPLE.unpack_from(self.buffer, HAND_OFFSET + 8)
        finally:
            win32event.ReleaseMutex(self.lock)

    def write(self, draft):
        raw = json.dumps(draft).encode() if draft else b""
        if len(raw) > HAND_OFFSET-DRAFT_OFFSET:
            raise ValueError("Layout preview exceeds session buffer.")
        win32event.WaitForSingleObject(self.lock, win32event.INFINITE)
        try:
            self.buffer[DRAFT_OFFSET:DRAFT_OFFSET+len(raw)] = raw
            struct.pack_into("<I", self.buffer, 4, len(raw))
            struct.pack_into("<I", self.buffer, 0, (self.version+1) & 0xffffffff)
        finally:
            win32event.ReleaseMutex(self.lock)

        win32event.SetEvent(self.changed)

    @property
    def version(self):
        return struct.unpack_from("<I", self.buffer)[0]

    def read(self):
        win32event.WaitForSingleObject(self.lock, win32event.INFINITE)
        try:
            size = struct.unpack_from("<I", self.buffer, 4)[0]
            return self.version, json.loads(self.buffer[DRAFT_OFFSET:DRAFT_OFFSET+size]) if size else None
        finally:
            win32event.ReleaseMutex(self.lock)
