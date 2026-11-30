"""Check the workspace pose stream with an unavailable DirectShow device."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import numpy as np


def check(root):
    source = root / "prototypes/webcam"
    sys.path.insert(0, str(source))
    import preview

    count = 2 * (preview.CURVE_SEGMENTS + 1)
    with tempfile.TemporaryDirectory() as folder:
        packet = Path(folder, "pose.bin")
        with (subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"],
                               stdin=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW) as host,
              packet.open("wb") as output):
            env = {key: value for key, value in os.environ.items() if not key.startswith("VRM_")}
            env.update(VRM_ACTIVE_ROLES="Center", VRM_POSE_PROFILE=str(Path(folder, "profile.json")),
                       VRM_POSE_HOST_PID=str(host.pid))
            with subprocess.Popen([sys.executable, "-B", str(source / "preview.py"), "--stream-pose",
                                   "--camera", "999"], env=env, stdout=output,
                                  creationflags=subprocess.CREATE_NO_WINDOW) as tracker:
                try:
                    deadline = time.monotonic() + 20
                    while packet.stat().st_size < count * 5 * 4 and time.monotonic() < deadline:
                        if tracker.poll() is not None:
                            raise RuntimeError(f"Pose stream exited during startup ({tracker.returncode})")
                        time.sleep(.05)
                    host.stdin.close()
                    if tracker.wait(10):
                        raise RuntimeError("Pose stream failed during shutdown")
                finally:
                    if tracker.poll() is None:
                        tracker.kill()
                    if host.poll() is None:
                        host.terminate()
        vertices = np.fromfile(packet, dtype="<f4", count=count * 5)
        if vertices.size != count * 5 or not np.isfinite(vertices).all():
            raise RuntimeError("Missing or invalid neutral pose geometry")
        if not np.all(np.ptp(vertices.reshape(count, 5)[:, :2], axis=0) > 0):
            raise RuntimeError("Neutral pose has zero projected area")
    print("Workspace produced neutral pane geometry without a camera and exited after host closure.")


if __name__ == "__main__":
    check(Path(sys.argv[1]).resolve())
