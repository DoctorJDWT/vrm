"""Run VRM's face and hand models on public, hash-identified MediaPipe fixtures."""
import hashlib
import os
from pathlib import Path
import sys
from urllib.request import urlopen

import cv2
import numpy as np

runtime = Path(os.environ.get("VRM_TEST_RUNTIME_ROOT", Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(runtime / "prototypes/webcam"))
from hand_gestures import CLOSED, LOST, NEUTRAL, OPEN, POINT, HandLandmarks
from preview import MODEL


# Expected VRM action and expected face count for each independent scene.
CASES = (
    ("fist.jpg", "43fa1cabf3f90d574accc9a56986e2ee48638ce59fc65af1846487f73bb2ef24", CLOSED, 0),
    ("pointing_up.jpg", "ecf8ca2611d08fa25948a4fc10710af9120e88243a54da6356bacea17ff3e36e", POINT, 0),
    ("pointing_up_rotated.jpg", "50ff66f50281207072a038e5bb6648c43f4aacbfb8204a4d2591868756aaeff1", POINT, 0),
    ("victory.jpg", "84cb8853e3df614e0cb5c93a25e3e2f38ea5e4f92fd428ee7d867ed3479d5764", NEUTRAL, 0),
    ("thumb_up.jpg", "5d673c081ab13b8a1812269ff57047066f9c33c07db5f4178089e8cb3fdc0291", NEUTRAL, 0),
    ("left_hands.jpg", "240c082e80128ff1ca8a83ce645e2ba4d8bc30f0967b7991cf5fa375bab489e1", OPEN, 0),
    ("portrait.jpg", "a6f11efaa834706db23f275b6115058fa87fc7f14362681e6abe14e82749de3e", LOST, 1),
)


def main():
    face = cv2.FaceDetectorYN.create(str(MODEL), "", (320, 240), .82, .3, 32)
    hand = HandLandmarks()
    for name, expected_hash, expected_pose, expected_faces in CASES:
        with urlopen("https://storage.googleapis.com/mediapipe-assets/" + name, timeout=15) as response:
            image = response.read(5_000_001)
        if hashlib.sha256(image).hexdigest() != expected_hash:
            raise ValueError(f"{name}: fixture hash mismatch")
        frame = cv2.imdecode(np.frombuffer(image, np.uint8), cv2.IMREAD_COLOR)
        hand.reset()
        pose = hand.track(frame, mirrored=True)[0]
        _, detected = face.detect(cv2.resize(frame, (320, 240), interpolation=cv2.INTER_AREA))
        faces = 0 if detected is None else len(detected)
        if (pose, faces) != (expected_pose, expected_faces):
            raise ValueError(f"{name}: expected pose {expected_pose}, faces {expected_faces}; got {pose}, {faces}")
        print(f"{name}: passed")


if __name__ == "__main__":
    main()
