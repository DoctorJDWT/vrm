# Camera and gesture qualification

Run these checks from the repository root with the webcam Python environment and the models staged by `Start-VrmWebcam.ps1`.

```powershell
bin/webcam/venv/Scripts/python.exe -B benchmarks/camera/verify_models.py
bin/webcam/venv/Scripts/python.exe -IsB -m unittest discover -s prototypes/webcam -p "test_camera*.py"
bin/webcam/venv/Scripts/python.exe -EsBu prototypes/webcam/preview.py --probe 3
```

The first command downloads seven SHA-256-identified public MediaPipe test images and decodes them in memory. On November 30, 2026 the shipped hand models recognized the fist, upright point, rotated point and open hand. The victory and thumbs-up fixtures produced a neutral gesture. The portrait produced one YuNet face and no hand. The other six fixtures produced no face. These are independent still-image checks. They do not measure moving-hand accuracy, user calibration accuracy or false activations per hour.

The second command exercises Windows process ownership with a simulated indefinitely blocked camera. Tests cover open and read deadlines, cancellation during a read, successful frame delivery on a replacement owner, and forced host termination while the camera owner is blocked. Windows reported that the owned process had exited after host termination. These tests run without a camera. Eight tests passed on this workstation.

The third command opens the configured DirectShow device and runs normal face tracking without displaying or saving images. The November 30 three-second run on camera index 0 received 46 frames and detected no faces. USB unplug and replug were not exercised.
