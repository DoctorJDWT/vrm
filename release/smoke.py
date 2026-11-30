"""Exercise the packaged runtime without opening a camera or changing Windows settings."""
from pathlib import Path
import sys
import tkinter

import cv2
import numpy
import PIL.ImageTk
import psutil
import win32api
from win32com.shell import shell

root = Path(sys.argv[1]).resolve()
source = root / "prototypes/webcam"
sys.path.insert(0, str(source))
import workspace
import preview
import layout_preview
import glass_panel
import window_zones
from hand_gestures import HandLandmarks, LOST, MODELS

for module in (cv2, numpy, PIL.ImageTk, psutil, win32api, shell, tkinter):
    if not Path(module.__file__).resolve().is_relative_to(root):
        raise RuntimeError(f"{module.__name__} came from outside the package")
app = tkinter.Tk()
app.withdraw()
app.iconbitmap(default=str(workspace.session.WORKSPACE_ICON))
app.destroy()
detector = cv2.FaceDetectorYN.create(str(preview.MODEL), "", (320, 240))
detector.detect(numpy.zeros((240, 320, 3), dtype=numpy.uint8))
if any(not (preview.MODEL.parent / name).is_file() for name in MODELS):
    raise RuntimeError("Missing hand tracking models")
hands = HandLandmarks()
blank = numpy.zeros((224, 224, 3), dtype=numpy.uint8)
if hands.track(blank, False)[0] != LOST or hands.infer(hands.hand, blank)[0].size != 63:
    raise RuntimeError("The packaged hand tracking models did not return the expected outputs")
if not (root / "bin/VrmPersistentAdapters.exe").is_file():
    raise RuntimeError("Missing adapter helper")
print("Packaged Tcl/Tk, Python extensions, tracking models, host and UI imports passed.")
