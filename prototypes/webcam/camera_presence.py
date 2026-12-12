"""Debounce face detections from the workspace camera."""

UNKNOWN, PRESENT, AWAY = range(3)
AUTO_HIDE_DELAY_SECONDS = 10


class CameraPresence:
    def __init__(self):
        self._reading = (UNKNOWN, None)
        self._candidate = None
        self._since = 0

    def update(self, face_seen, now):
        state, last_frame = self._reading
        if face_seen is None:
            self._candidate = None
            self._reading = (UNKNOWN, None)
            return
        if last_frame is not None and now - last_frame > .5:
            self._candidate = None
            state = UNKNOWN
        candidate = PRESENT if face_seen else AWAY
        if candidate != self._candidate:
            self._candidate, self._since = candidate, now
        if now - self._since >= (.5 if face_seen else AUTO_HIDE_DELAY_SECONDS):
            state = candidate
        self._reading = (state, now)

    def at(self, now):
        state, last_frame = self._reading
        return state if last_frame is not None and now - last_frame <= .5 else UNKNOWN
