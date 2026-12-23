<img src="assets/icon.svg" width="64" height="64" alt="">

# VRM

## Install the Windows workspace

On Windows 11 x64 build 26100 or later, install VRM Workspace. **VRM Workspace** in Start opens your last mode and defaults to Monitor mode on first use. **VRM Window mode** opens the tracked window zones directly. **Restore physical desktop** closes a session and recovers the display configuration after an interruption. Logs are in `%LOCALAPPDATA%\VRM`. [Release builds](release/README.md) · [Physical acceptance](release/ACCEPTANCE.md)

## Try the quick tutorial

The quick tutorial opens automatically when your first VRM workspace finishes loading. To revisit it, open the **VRM workspace** icon in the Windows notification area and choose **Settings → Help**. Try head tracking, preview a layout change, and move an app. The instructions follow your current mode.

## Choose a workspace mode

**Monitor mode** uses separate Windows displays, webcam tracking and a perspective projector. It uses the primary physical monitor and needs a webcam. If additional physical monitors are active at startup, VRM temporarily disables them and restores their original display modes and arrangement when the workspace closes. The first launch requests approval to set up the virtual displays. In workspace Settings, choose **Switch to Window mode** to restore the physical desktop and open the zone editor.

**Window mode** uses the same full-screen background, webcam tracking, perspective, curvature, tray and layout editor as Monitor mode. An empty zone appears as tinted glass with a centered plus. Filling a zone captures the selected app window into that surface. All zones share one projector on the physical display. Start it from this checkout with `.\Start-VrmWebcam.ps1 -WindowMode`.

- Center starts as the main zone and shows your physical Windows desktop, including the taskbar. Click **+** in an empty zone to open the live thumbnail picker. Use **Ctrl+click** on a filled zone to reopen it. Click an app card, or use the arrow keys and Enter. Escape dismisses the picker.
- Select **Windows desktop** in the picker to move the desktop and taskbar to that zone. Its previous app moves to the vacated zone. You can also choose a zone in **Settings → Window zones → Set as main desktop**. VRM remembers the main zone on restart.
- Drag a window by its projected title bar, or **Alt-drag** it from anywhere in the window. The window follows the pointer across the workspace and moves to the zone where you release it. Dropping an assigned app onto the main desktop restores its original native placement. **Ctrl+Alt+1–9** assigns the foreground window in layout order, starting with Center. Borderless games can be selected by thumbnail.
- Open **Settings** from the VRM tray icon or right-click the uncovered workspace background. Choose **Edit zone layout** to move, tilt or curve zones, set their size under **Size & shape**, then **Apply layout**. **Use monitor layout** copies your current Monitor mode arrangement. Each mode saves its own active layout and can use the shared saved layout thumbnails.
- **Picture**, **Black** and the Wallpaper Engine controls affect the full background in both modes. Camera auto-hide follows the shared visibility settings. **Close workspace** restores the assigned windows. **Switch to Monitor mode** opens the virtual displays.

**Hybrid mode** uses one real Windows virtual display as the primary desktop, including Start and the taskbar. The rest of your layout uses floating window zones. When an app is assigned to a floating zone, VRM moves its source window off the home display so it appears only in that zone. To start from Window mode, go to **Settings → Window zones**, select the home zone and choose **Use as virtual home**. To launch directly, use **VRM Hybrid mode** from Start or run `.\Start-VrmWebcam.ps1 -HybridMode` from this checkout.

In **Window mode** or **Hybrid mode**, open **Settings → Tracking → Hand gestures**, turn it on, and choose **Calibrate pointing**. Point at each of the five targets and press **Space**, then hold your aim until the target moves. Use one hand throughout the five targets. Either hand can control the dot, and you can run calibration again with your other hand to improve its accuracy. Close Settings when you finish. Hold the dot over a floating app until it turns blue to select it. Pinch your thumb and index finger to grab, move to another zone, then extend your index finger to drop. Hold a fist to shrink the selected app or an open palm to restore it to the full zone. Recalibrate if you move the webcam. Tracking runs locally on the same webcam. Source checkouts download hand models on first use.

VRM projects a centered monitor pane and an optional left pane onto a Windows desktop. It captures separate extended displays through Windows Graphics Capture and copies the selected rectangles into a Direct3D 11 swap chain at 1:1. The surround is black.

The render thread waits for capture events and a slot in the DXGI flip-model queue. When multiple frames arrive before the next composition, it uses the most recent frame available from each display. The exit report includes projected frame counts, superseded captures, and time from dequeuing the center frame to calling Present. Those timings cover the compositor. PresentMon can trace the subsequent display presentation.

On Windows 11 24H2 and later, the center capture requests an update interval of zero when the TV refreshes faster than the system default capture interval. This lets Windows Graphics Capture follow a high-refresh source. A 60 Hz TV, a side pane, or an earlier Windows release uses the system default interval.

In Monitor mode, **Settings → Options → Performance → Display priority** defaults to **Off**. Choose **Center monitor** or **Active app** to let VRM slow other monitors when the priority monitor needs more frames. Leave the optional Center FPS goal blank to use Center’s refresh rate (up to 360 FPS), or enter a goal from 30 to 360. An active side monitor targets its own refresh rate. Select **Apply priority** to save. **Current target** shows the applied priority monitor and FPS target.

If your display and virtual Center support a faster refresh rate at their current resolutions, VRM offers **Use higher physical refresh** when you first open Monitor mode on that setup. Review the switch and choose **Apply choices** or **Keep current settings**. You can change the choice later under **Settings → Options → Performance → Output & refresh**. VRM uses a shared rate up to 165 Hz and restores your previous physical rate when you leave Monitor mode.

## GPU failures and administrator prompts

In Monitor mode, VRM returns an escaped pointer from the physical projector to Center when no mouse button is down. Press **Ctrl+Alt+F10** to recenter manually. Recovery pauses while monitors are hidden, while editing or snipping, and when another app confines the cursor outside Center.

If Windows dims the screen but the administrator prompt is invisible, press **Esc** to cancel. In Monitor mode, open **Settings → Help & recovery → Desktop recovery** and turn on **Keep physical display primary for UAC**. VRM briefly restarts projection and remembers the choice after the first frame. This keeps the physical display at the Windows desktop origin without changing saved pane positions or UAC security settings.

Windows may move the taskbar or launch games on the physical display. While this option is enabled, press **Ctrl+Alt+F8** to open Settings even if the tray is hidden. Turn the switch off to make Center primary again. If a prompt still isn't visible, cancel it, press **Ctrl+Alt+F12**, wait for the physical desktop to return, and retry there. Do not approve an unseen prompt.

New Monitor sessions without a saved preference default to physical primary. Existing choices win. The secure desktop stays under Windows control; VRM waits for desktop access before retrying a failed projection. It never approves or reproduces an elevation prompt.

With physical primary, click the live notification-area preview on Center to reach the physical taskbar, then click the actual Windows Wi-Fi or volume control. Move away after closing the flyout to return. **Ctrl+Alt+F7** toggles the physical desktop manually and works even when Explorer cannot supply a preview. Both features require that shortcut to be available. If another app locks the pointer to its window, release it first.

Use **Win+Shift+S** for a native snip or **Win+Shift+R** for recording. During capture, **Ctrl+Alt+F7** switches pointer confinement to the physical output and back without lowering projection. Use the Windows toolbar to start, pause, stop or cancel. VRM does not draw its own toolbar. Check the selected region before recording; the physical projection can include multiple desktops.

Monitor mode samples Windows committed memory once per second. Under pressure, non-priority side panes are limited to 30 FPS, or 15 FPS at critical pressure. Center and the focused priority pane keep their normal budgets. This reduces rendering work, not the memory reserved by other processes. Repeated Center callbacks without timestamp progress are logged, not treated as proof that a restart is safe.

After the first frame, the workspace watches for completed presents or intentional idle frames. After 20 seconds without progress it logs `Projection watchdog` with the renderer PID, last stage and counters, requests close, and gives the projector five seconds before forcing it to stop. Recovery reuses the display layout when possible. Screen-off, suspend, inaccessible desktop and long supervisor pauses reset the timer. Verification runs do not use the watchdog. This detects a stuck render thread, not frozen content that is still being presented.

When the renderer detects a D3D11 device failure, it saves up to eight local reports in `%LOCALAPPDATA%\VRM\gpu-failures`. The last 64 samples normally cover about 16 seconds. They include cumulative monitor capture and presentation counters, frame-slot timeouts and the longest CPU-side Present duration per interval. `QpcHz` converts counter ticks to seconds. The recorded stage is where VRM noticed the failure, not proof of which process caused it. A hard freeze or forced termination may leave no report.

For a Windows GPU timeout, match the report's UTC timestamp to the local time of the `WATCHDOG-YYYYMMDD-HHMM.dmp` file under `C:\Windows\LiveKernelReports\WATCHDOG`. If needed, copy just the matching files from an elevated terminal while VRM is closed. Keep memory dumps private.

## Webcam perspective preview

Run the sample scene on the main screen with a Logitech C920 or another DirectShow camera.

```powershell
.\Start-VrmWebcam.ps1
```

The preview needs Python with OpenCV 4.8 or newer, NumPy, Pillow, and Tkinter. The launcher downloads the OpenCV YuNet face detector on first use. It uses camera 0 by default. Pass `-Camera` to select another index or `-Windowed` to leave the desktop visible. The default physical screen width is 0.70 m. Set `-ScreenWidth 1.44` for an approximately 65-inch 16:9 TV.

To use the desktop shortcut without relying on Windows Explorer's PATH, set up VRM's local Python environment once from the project folder with Python 3.12 installed.

```powershell
py -3.12 -m venv bin/webcam/venv
.\bin\webcam\venv\Scripts\python.exe -m pip install opencv-python-headless numpy Pillow pywin32 psutil
```

Face the screen for the initial calibration, then lean left, right, up, and closer to see the perspective update. Use **Recenter** after changing your seat or camera position. **Exit** closes the preview and releases the webcam. Processing stays local, and camera frames are discarded after processing.

This test estimates head translation from webcam landmarks and apparent face size.

To test live content and click mapping on the center panel, run:

```powershell
.\Start-VrmWebcam.ps1 -LiveApp
```

Live mode builds the Windows test app and installs the pinned Windows Graphics Capture wrapper in the local build directory. It uses .NET 10 and Python with pywin32. Click one of the five targets, move your head, then click another. The real source window changes the target color and increments its count. The side panels display samples. OpenGL warps the panels on the GPU and uploads a fresh texture when the captured app changes. Windows Graphics Capture frames are still read through CPU memory. This proof routes left clicks to the test app. General app input and direct GPU texture capture are separate implementation steps.

### Put your open apps on the three tracked panels

Run `.\Start-VrmWebcam.ps1 -Windows` and select three open, unminimized windows in left, center, right order. VRM captures each window independently and preserves its aspect ratio. Left clicks are forwarded to the projected window's client area. Support for these background mouse messages varies by application. Right-click a panel to switch to the original app for normal keyboard and mouse input. Return to VRM through the taskbar or Alt+Tab. Exiting VRM releases the captures and leaves the three selected apps open.

## Run the first prototype

### Split one screen using the Windows display layout

```powershell
.\Start-VrmG7Test.ps1 -Split
```

Windows sees three independent virtual displays. The G7 shows those displays in the same arrangement as Windows Display Settings. The pointer crosses shared edges and stays inside the three displays. Click, drag, scroll, and type normally. The black area has no desktop underneath it.

Press **Ctrl+Alt+F12** to exit split mode. To rearrange the panes, exit, move the three virtual displays in **Settings > System > Display**, and launch split mode again. Keep the virtual displays connected along their edges. VRM fits the entire arrangement onto the G7, scaling it down uniformly if needed.

### Three independent virtual displays on the Odyssey G7

```powershell
.\Start-VrmG7Test.ps1 -ThreePanes -Demo -Seconds 0
```

The G7 projects a 1920 × 1080 virtual center and two portrait virtual displays on the right. Use 448 × 800 side displays for the native-size test or 1080 × 1920 portrait desktops for apps that need more room. Each demo pane has its own editable test box. Click into a box to type or scroll, then move to another pane on the G7. **Ctrl+Alt+F12** closes the projection. Use `-ThreePanes` by itself to project the live virtual desktops.

For native hover and dragging, point to a pane and press **Ctrl+Alt+F9**. Windows then keeps the real cursor in that virtual desktop, and its captured cursor appears in the pane. Press **Ctrl+Alt+F10** to return to the G7 and switch panes. Without the handoff, the preview forwards clicks and scrolling while your pointer stays on the G7.

If you need to recreate the profile after reinstalling the driver, run `.\Setup-VrmVirtualDisplays.ps1 -ThreePanes` and set the three extended `VDD by MTT` desktops in Windows Display Settings to 1920 × 1080, 448 × 800, and 448 × 800. The launcher locates these displays by name and resolution.

### Mirror three physical desktops on the Odyssey G7

```powershell
.\Start-VrmG7Test.ps1 -PhysicalMirrors
```

The G7 shows its own full desktop in the center and both portrait desktops side by side on the right. The panes scale to fit. Clicking a pane sends input to the source desktop. A center click briefly reveals the real desktop so Windows can deliver the click to the window underneath. **Ctrl+Alt+F10** brings the pointer back to the projected center, and **Ctrl+Alt+F12** closes the projection. Add `-Demo` for a timed run with test patterns.

### Virtual-display test on the Odyssey G7

The G7 test uses a 1920 × 1080 virtual center and a 944 × 1080 virtual side, both at 60 Hz initially. In this setup Windows names both sources `VDD by MTT`. The launcher matches them by desktop resolution and locates the G7 by name.

```powershell
.\Start-VrmG7Test.ps1 -Demo
.\Start-VrmG7Test.ps1
```

Run the demo first. It shows two independent moving patterns for 12 seconds. Press **Ctrl+Alt+F12** to return to the desktop immediately. Then run the live command after moving a game onto the 1920 × 1080 virtual display and a browser or chat window onto the 944 × 1080 virtual display. In the game, select the virtual center and use borderless fullscreen. **Win+Shift+Left or Right** moves eligible windows between displays. **Ctrl+Alt+F10** returns the pointer from a source display to the projected center, where you can click either pane.

If the virtual displays need to be set up again on this PC, run `.\Setup-VrmVirtualDisplays.ps1` with the staged 25.7.23 [Virtual Display Driver release](https://github.com/VirtualDrivers/Virtual-Display-Driver/releases/tag/25.7.23), approve the Windows prompt, and use Display Settings to select 1920 × 1080 for one virtual display and 944 × 1080 for the other. For the separate 120 Hz test, select 120 Hz on the physical G7 and the virtual center. The launcher uses the existing Windows display modes.

### Run with explicit display IDs

Use Windows 10 version 2004 or later and the .NET 10 SDK. From the project directory, build and list the connected displays. The list includes the Windows desktop geometry and active signal timing.

```powershell
dotnet build
dotnet run --no-build -- --list
```

On the development PC, displays 1 and 2 were the portrait source monitors and display 3 was the primary. Run a timed test with independent moving patterns, corner markers, and one-pixel stripes.

```powershell
dotnet run --no-build -- --source 1 --side 2 --output 3 --demo --seconds 10
```

To project the live desktop contents, omit `--demo`. Omit `--side` for the center only. Use `--size 3776x2124` to set the exact center dimensions on an 8K output when the source is large enough. The app uses the center of the source display when the selected pane is smaller than the source.

- Click a pane to move the Windows pointer to the corresponding location on the source display and deliver the click. The source app then receives keyboard and wheel input normally.
- Press **Ctrl+Alt+F10** to move the pointer back to the projected center. Press **Ctrl+Alt+F12** to close the projector and return to the desktop.
- Set a game to borderless on the center source display. Use a source resolution that fits the full pane if you want the whole game visible at 1:1. Games that lock the mouse may require their own cursor-release control before switching.

The current prototype consumes existing physical or virtual displays. It needs a separate installed virtual-display driver to create virtual outputs. The current monitor test used physical displays and demo windows. Game focus behavior and sustained 120 Hz presentation still need validation.

The C++ and Rust compositor benchmarks have their own build instructions and measured comparison with C#. [Native compositor benchmarks](benchmarks/README.md)

### Three head-tracked Windows monitors on the G7

For fast mode on a development checkout, install the original Virtual Display Driver adapter for Center, then launch with `.\Start-VrmWebcam.ps1 -PersistentAdapters` from an ordinary PowerShell window. Approve the one-time Windows prompt to install the VRM display service. Subsequent launches use the demand-start service to connect the selected VRM adapters. Closing VRM or switching to Window mode restores the physical desktop and disconnects the virtual display targets from Windows Display Settings. The driver package and device registrations stay installed for the next session.

To disconnect the adapters left running by an older development build, exit VRM and run `.\Setup-VrmPersistentAdapters.ps1 -Disconnect`. Approve the Windows prompt. To remove the development display service, close VRM and run `bin\VrmPersistentAdapters.exe remove-service` from an administrator terminal. To delete the VRM-owned side device registrations, run `.\Setup-VrmPersistentAdapters.ps1 -Remove`.

For a temporary-adapter session on a machine without the persistent VRM pair, with just the physical monitor active and the three Virtual Display Driver outputs installed, run `.\Start-VrmWebcam.ps1 -IsolatedAdapters`. Approve the Windows prompt for VrmTemporaryAdapters.exe. The launcher builds this helper from prototypes/adapter/TemporaryAdapters.c with uv and Zig. It creates two software device instances of the installed driver. Each pane uses one output from a separate adapter instance. The helper closes the temporary instances when the session ends. Use `-Desktops` to compare all three outputs on the original adapter. The session extends Windows across three 1920 × 1080 virtual monitors, with a center matched to the physical refresh rate when supported (up to 165 Hz) and 60 Hz sides. The center becomes primary. The Direct3D compositor samples GPU-resident desktop textures on the physical output. The webcam process sends the projected monitor geometry. Each pane pivots about its fixed on-screen center to face the viewer. Leaning changes orientation while the projection viewpoint stays fixed. The webcam averages head position and ignores shifts within roughly 12 mm of the tracked target. A sustained lean eases the panes toward the new viewing direction. Losing the face holds the last orientation. Each pane shows the count of distinct capture timestamps submitted in successful projector presents per second and its configured refresh rate. A static desktop may reach zero.

On the tested six-monitor 4K165 setup, a brief hitch can occur during the first minute after opening the workspace. For a latency-sensitive game, opening VRM about 45 seconds before starting the game avoided the hitch during two measured workloads. [Performance measurements](PERFORMANCE-REVIEW.md)

Move the native Windows pointer across pane edges, drag a window by its title bar, or maximize it on the destination monitor. In automatic placement, the pointer crosses at the same visible column or row on the next pane, using the current projection even when the desktops have different resolutions or sizes.

VRM saves each identifiable window’s virtual monitor, position, size, and maximized state as you work. After a crash or reboot, open VRM and reopen your apps, or let Windows reopen them at sign-in. VRM places the matching windows on their saved monitors. It matches by app and window title, and can also match a changed title when there is only one saved and one open window for that app. Enable **Settings → General → Startup → Start with Windows** to open your last workspace mode when you sign in. VRM registers a sign-in task for your Windows account with no configured delay. Projection and tracking start on your interactive desktop after sign-in. Turning the switch off removes the task. An existing enabled VRM Startup shortcut migrates when you open the updated copy.

If Windows opens or restores an app on the physical projector display, VRM brings its window onto the center desktop. A dialog follows its owner when the owner is on a virtual monitor. Minimized apps get a pane for their next restore. You can move a window to either side and maximize it there.

Click the **VRM workspace** icon in the Windows notification area beside the clock (or under the hidden-icons arrow). Choose **Settings**, **Hide monitors** / **Show monitors**, or **Close VRM**. Use **Hide FPS** or **Show FPS** to toggle the FPS and refresh-rate overlay on all panes. VRM remembers the overlay setting between sessions. Closing the settings window returns it to the tray. Closing VRM, or pressing **Ctrl+Alt+F12**, restores the physical desktop and saved window placements.

Use **Recenter** from the VRM tray menu or **Settings → Tracking** to make your current head position the neutral position for tracking.

In **Settings → Displays → Edit monitor layout**, choose **Add monitor** and accept the frame-rate warning to activate one unused virtual display output. Select the **×** in the upper-right corner of a monitor to remove it. Center stays active as the primary Windows display. Apply any layout edits you want to keep before changing which monitors are active. VRM briefly restarts the projection, reopens the layout editor, and remembers the active monitors and their settings. The persistent setup uses one output per adapter for the first six monitors. It can use spare outputs for layouts of up to nine.

Under **Size & shape** in the layout editor, **Screen diagonal** sets the face-on frame size in inches at zero depth offset. Choose a preset, such as **32** for Center or **27** for a side monitor. Set the monitor’s resolution and orientation separately in **Display mode**. The estimate uses the physical output’s reported active area and the projected frame corners. If the reported dimensions are inaccurate or unavailable, select **Calibrate physical screen** and enter the measured corner-to-corner diagonal of the lit panel. VRM remembers this calibration for that output.

Drag the monitors into rough positions, then select **Smart Align** to bring neighboring edges together. Tap an arrow in the selected monitor’s center to nudge it, hold to slide, or drag along the axis. Red moves horizontally, green moves vertically, and blue changes depth. Drag the matching rings to tilt, turn, or roll. **Apply layout** saves the preview. **Duplicate monitor** applies the current edits, creates an independently movable copy on an unused output, and reopens the editor with the copy selected.

In **Settings → Displays**, select a numbered tile or use the monitor list. **Identify** opens the live editor and briefly labels each display. Numbers correspond to VRM roles, not Windows device IDs. Drag a tile in the editor or move the full-size preview. **Display mode** opens the selected display’s resolution and refresh controls directly. In Window and Hybrid modes, app zones use **Window source** instead.

Settings has three tabs: **Displays** for layout and display modes, **Tracking** for recentering and camera controls, and **Options** for appearance, performance, workspace mode and startup. **Help** opens the tutorial, shortcuts, logs and desktop recovery. Drag any window edge or corner to resize Settings or the layout editor. Drag the title bar to move the window. VRM remembers the size and scrolls long pages without moving the footer.

Under **Displays > Saved layouts**, select **Save current layout** to keep the applied monitor setup. Select a preview to switch layouts. The active layout is marked current. Use **Rename** or **Remove** beside a preview to manage it. A switch that changes Windows display settings briefly restarts projection.

Select **Move sides with Center** to attach each side pane to the center pane's nearest vertical edge. The side panes rotate around their seams as the webcam tracks you. Each seam stays vertically centered, including with portrait displays of different heights. In **Edit monitor layout**, drag the center to move the group or set a pane's size under **Size & shape**. Clearing **Move sides with Center** restores the saved independent placements and angles.

In **Edit monitor layout**, select a monitor and open **Follow head movement**. Use **Horizontal** and **Vertical** to choose which head movements that monitor follows. Both are enabled by default. Clear both to turn off head tracking for that monitor. Hinged sides still move with the center pane to stay attached. Select **Apply layout** to save each monitor's settings. VRM saves **Snap to grid and monitors** as soon as you toggle it.

For a static workspace, sit where you want the monitors to aim. In **Follow head movement**, select **Capture camera aim** to preview every monitor at that camera position, then **Apply layout** to save it. The monitors hold that aim as you move and when you reopen the workspace. With the layout editor closed, VRM releases the camera when gestures and camera auto-hide are off. Opening the editor wakes tracking for a fresh capture. Capture again to aim from a different seat, or choose **Resume tracking** and apply to follow head movement again.

For a camera-free setup, open **Tracking → Manual position**. Enter the perpendicular distance from your eyes to the TV, horizontal offset from the TV center (negative left, positive right), and eye height relative to the TV center (negative below, positive above), all in centimeters. Select **Align monitors** to save the position and aim every monitor independently toward your eyes. Manual alignment overrides hinge and rotation tracking while active. Select **Use camera tracking** to return to live tracking. Camera auto-hide and hand gestures can still use the camera if enabled.

In **Edit monitor layout**, select any monitor and adjust **Curvature (degrees)** under **Size & shape**. Use 0° for a flat monitor or up to 90° for a stronger horizontal curve. The layout preview updates as you adjust the value. Select **Apply layout** to save the curvature for that monitor.

Under **Appearance → Background**, **Picture** fills the space behind the panes with a photo. The picture stays fixed to the physical screen while the panes rotate. VRM centers and crops it to fill the output and remembers a local copy for the next session. Select **Black** to clear it.

Select **Hide monitors** to shrink the panes toward the same bottom-center point on the physical screen over 400 ms. Revealing them reverses the motion back to their configured positions and sizes. The virtual desktops stay connected and a live wallpaper continues playing. A single left click anywhere restores the panes and is consumed by VRM.

Turn on **Camera auto-hide** in **Settings → Tracking** to hide the monitors after about ten continuous seconds without a face in view. Settings shows whether the camera sees a face and pauses auto-hide while open. Under **Show again**, choose **When I return** to reveal when the camera detects a face, or **Any key or click** to reveal with keyboard or mouse input. When the camera hides the monitors, a notice on the wallpaper shows how to bring them back. You can also choose **Show monitors** from the VRM tray. Both settings are saved, and camera auto-hide starts off by default.

Open **Displays → Edit monitor layout** to show grid lines and handles over the live desktops and wallpaper on the physical output. Drag the contents of a pane to move it and set its screen diagonal under **Size & shape** to resize it. Choose **Fit available space** to find the largest size at the current position that clears the output edges and neighboring monitors. Placement offsets measure the monitor's projected center from the center of the physical output, as a percentage of its width or height. Positive values move right or down. Panning stops when the projected outline reaches the physical output edge. At the neutral tracking pose, zero turn and tilt place an independent flat frame parallel to the output. The turn and tilt rings follow the monitor's projected horizontal and vertical directions. Increasing **Depth offset** brings a monitor closer and makes it appear larger. Decreasing it moves the monitor farther away and makes it appear smaller. The preview follows the pointer before Apply. The head pose is held steady during editing so the handles stay under the pointer. Open **Precise placement** for Horizontal, Vertical, Depth, Turn, Tilt and Roll. **Reset pose** undoes changes to those six values for the selected display without resetting its size or refresh rate. **Snap to grid and monitors** aligns pane edges and centers to the 5% grid and neighboring panes. Select a **Frame ratio** to lock the pane's shape, including 21:9, 29:9 and 32:9. VRM fits the Windows desktop inside that shape and adds black bars when the aspects differ. **Match desktop** follows the actual resolution and orientation. Select **Apply layout** to save, or **Cancel** to discard the draft. **Display mode** sets each virtual display's resolution, refresh rate and orientation. **Automatic** matches the center to the output up to 165 Hz and targets 60 Hz for the sides. Select a rate listed for the chosen resolution to override it. Under **Windows desktop position**, Desktop X and Y control where the pointer crosses between desktops, in desktop pixels relative to the primary center monitor. Leave X and Y blank for automatic placement. Windows desktops must touch along an edge and cannot overlap. Applying a Windows mode or topology change briefly restarts the projection. Settings are remembered by monitor role.

In **Display mode**, select **Aspect ratio** and then **Resolution**. The list shows the modes the virtual display driver reports for that ratio. With **Size & shape → Frame ratio** set to **Match desktop**, the projected frame follows the selected resolution and orientation.

For a square desktop, choose **1:1**. For a 5120 × 2160 desktop like the LG UltraGear 5K2K, choose **21:9**. For a 5120 × 1440 or 7680 × 2160 desktop like the Samsung Odyssey G9, choose **32:9**. If those resolutions are missing on an existing Virtual Display Driver setup, close VRM and run `.\Setup-VrmVirtualDisplays.ps1` to add the modes at 60 Hz and restart the virtual adapters.

With Wallpaper Engine running, set a wallpaper for your physical monitor in Wallpaper Engine. In VRM, choose **Settings → Options → Appearance → Background → Follow Wallpaper Engine**. VRM uses that monitor's wallpaper and follows selection changes within a few seconds. VRM remembers this setting between sessions. To choose a separate wallpaper, use **Browse wallpaper…** and select its `project.json` or media file. Wallpaper Engine's **Open in Explorer** command shows the wallpaper's folder. Choose **Picture** or **Black** to stop following.

VRM captures the wallpaper from a borderless Wallpaper Engine window at up to 1920 pixels wide, matching the physical display's aspect ratio. On Windows 11 build 26100 and newer, VRM requests a 30 FPS limit for this capture. If the animation freezes, check Wallpaper Engine's fullscreen playback rule for Vrm.exe. [Wallpaper Engine command reference](https://help.wallpaperengine.io/en/functionality/cli.html)

To measure the saved layout on the persistent adapters, close VRM and run `.\Start-VrmWebcam.ps1 -PersistentAdapters -VerifyRefresh`. VRM runs moving test windows on every enabled pane for three 60-second rounds, with a side app in the foreground for the third round when sides are enabled. Camera auto-hide pauses during the test. The verifier reads each pane's frame marker from the physical Windows output and reports delivered rates, missing IDs and longest gaps. It also checks center frame IDs at composition. VRM leaves the workspace open and saves projector and verification logs under `bin/measurements`.

The verifier also times each matched frame from the benchmark app's Present call to the Windows desktop update on the physical output. For an instrumented comparison, pass `--compare-desktops` to `benchmarks/desktop/verify.py` when measuring a running projector with logging enabled. This opens an additional reader on the virtual desktop and compares update timestamps for the same source frames at both outputs. Both measurements end before panel scanout.
