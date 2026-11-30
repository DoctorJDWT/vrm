<img src="assets/icon.svg" width="64" height="64" alt="">

# VRM

## Install the Windows workspace

On Windows 11 x64 build 26100 or later, install VRM Workspace. **VRM Workspace** in Start opens your last mode and defaults to Monitor mode on first use. **VRM Window mode** opens the tracked window zones directly. **Restore physical desktop** closes a session and recovers the display configuration after an interruption. Logs are in `%LOCALAPPDATA%\VRM`. [Release builds](release/README.md) · [Physical acceptance](release/ACCEPTANCE.md)

## Try the quick tutorial

The quick tutorial opens automatically when your first VRM workspace finishes loading. To revisit it, open the **VRM workspace** icon in the Windows notification area and choose **Settings → Quick tutorial**. Try head tracking, preview a layout change, and move an app. The instructions follow your current mode.

## Choose a workspace mode

**Monitor mode** uses separate Windows displays, webcam tracking and a perspective projector. It needs one active physical monitor and a webcam. The first launch requests approval to set up the virtual displays. In workspace Settings, choose **Switch to Window mode** to restore the physical desktop and open the zone editor.

**Window mode** uses the same full-screen background, webcam tracking, perspective, curvature, tray and layout editor as Monitor mode. An empty zone appears as tinted glass with a centered plus. Filling a zone captures the selected app window into that surface. All zones share one projector on the physical display. Start it from this checkout with `.\Start-VrmWebcam.ps1 -WindowMode`.

- Center starts as the main zone and shows your physical Windows desktop, including the taskbar. Click **+** in an empty zone to open the live thumbnail picker. Use **Ctrl+click** on a filled zone to reopen it. Click an app card, or use the arrow keys and Enter. Escape dismisses the picker.
- Select **Windows desktop** in the picker to move the desktop and taskbar to that zone. Its previous app moves to the vacated zone. You can also choose a zone in **Settings → Window zones → Set as main desktop**. VRM remembers the main zone on restart.
- Drag a window by its projected title bar, or **Alt-drag** it from anywhere in the window. The window follows the pointer across the workspace and moves to the zone where you release it. Dropping an assigned app onto the main desktop restores its original native placement. **Ctrl+Alt+1–9** assigns the foreground window in layout order, starting with Center. Borderless games can be selected by thumbnail.
- Open **Settings** from the VRM tray icon or right-click the uncovered workspace background. Choose **Edit zone layout** to drag, resize, tilt or curve zones, then **Apply layout**. **Use monitor layout** copies your current Monitor mode arrangement. Each mode saves its own active layout and can use the shared saved layout thumbnails.
- **Picture**, **Black** and the Wallpaper Engine controls affect the full background in both modes. Camera auto-hide follows the shared visibility settings. **Close workspace** restores the assigned windows. **Switch to Monitor mode** opens the virtual displays.

**Hybrid mode** uses one real Windows virtual display as the primary desktop, including Start and the taskbar. The rest of your layout uses floating window zones. When an app is assigned to a floating zone, VRM moves its source window off the home display so it appears only in that zone. To start from Window mode, go to **Settings → Window zones**, select the home zone and choose **Use as virtual home**. To launch directly, use **VRM Hybrid mode** from Start or run `.\Start-VrmWebcam.ps1 -HybridMode` from this checkout.

In **Window mode** or **Hybrid mode**, open **Settings → Hand gestures**, turn it on, and choose **Calibrate pointing**. Point at each of the five targets and press **Space**, then hold your aim until the target moves. Use one hand throughout the five targets. Either hand can control the dot, and you can run calibration again with your other hand to improve its accuracy. Close Settings when you finish. Hold the dot over a floating app until it turns blue to select it. Pinch your thumb and index finger to grab, move to another zone, then extend your index finger to drop. Hold a fist to shrink the selected app or an open palm to restore it to the full zone. Recalibrate if you move the webcam. Tracking runs locally on the same webcam. Source checkouts download hand models on first use.

VRM projects a centered monitor pane and an optional left pane onto a Windows desktop. It captures separate extended displays through Windows Graphics Capture and copies the selected rectangles into a Direct3D 11 swap chain at 1:1. The surround is black.

The render thread waits for capture events and a slot in the DXGI flip-model queue. When multiple frames arrive before the next composition, it uses the most recent frame available from each display. The exit report includes projected frame counts, superseded captures, and time from dequeuing the center frame to calling Present. Those timings cover the compositor. PresentMon can trace the subsequent display presentation.

On Windows 11 24H2 and later, the center capture requests an update interval of zero when the TV refreshes faster than the system default capture interval. This lets Windows Graphics Capture follow a high-refresh source. A 60 Hz TV, a side pane, or an earlier Windows release uses the system default interval.

In Monitor mode, open **Settings → Performance** and enter a **Priority FPS goal**, such as 165. Choose **Always prioritize Center** or **Follow the active app**. Each pane's refresh setting caps its update rate. With follow mode, a side pane configured for 60 Hz targets 60 FPS when active, while Center uses the entered goal up to its own refresh rate. If a focused side falls behind, VRM can slow the other side panes while preserving Center’s configured capture budget up to its available refresh rate. When Center has focus, the side panes can all slow down. Apps control their own rendering rates. The goal defaults to **Off**.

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

For persistent fast mode, close VRM with only the physical monitor active, then run `.\Setup-VrmPersistentAdapters.ps1` once and approve the Windows prompt. Setup reuses the original display adapter for Center and provisions five VRM-owned side adapters with the installed Virtual Display Driver. Launch with `.\Start-VrmWebcam.ps1 -PersistentAdapters` from an ordinary PowerShell window. Closing VRM detaches the virtual displays and restores the desktop. The persistent adapters remain available for the next launch. The existing `-IsolatedAdapters` launcher also reuses the persistent adapters when installed.

To remove the VRM-owned side adapters, exit VRM and run `.\Setup-VrmPersistentAdapters.ps1 -Remove`. Removal requires administrator approval and leaves the original virtual display adapter installed.

For a temporary-adapter session on a machine without the persistent VRM pair, with just the physical monitor active and the three Virtual Display Driver outputs installed, run `.\Start-VrmWebcam.ps1 -IsolatedAdapters`. Approve the Windows prompt for VrmTemporaryAdapters.exe. The launcher builds this helper from prototypes/adapter/TemporaryAdapters.c with uv and Zig. It creates two software device instances of the installed driver. Each pane uses one output from a separate adapter instance. The helper closes the temporary instances when the session ends. Use `-Desktops` to compare all three outputs on the original adapter. The session extends Windows across three 1920 × 1080 virtual monitors, with a center matched to the physical refresh rate when supported (up to 165 Hz) and 60 Hz sides. The center becomes primary. The Direct3D compositor samples GPU-resident desktop textures on the physical output. The webcam process sends the projected monitor geometry. Each pane pivots about its fixed on-screen center to face the viewer. Leaning changes orientation while the projection viewpoint stays fixed. The webcam averages head position and ignores shifts within roughly 12 mm of the tracked target. A sustained lean eases the panes toward the new viewing direction. Losing the face holds the last orientation. Each pane shows the count of distinct capture timestamps submitted in successful projector presents per second and its configured refresh rate. A static desktop may reach zero.

Move the native Windows pointer across pane edges, drag a window by its title bar, or maximize it on the destination monitor. In automatic placement, the pointer crosses at the same visible column or row on the next pane, using the current projection even when the desktops have different resolutions or sizes.

VRM saves each identifiable window’s virtual monitor, position, size, and maximized state as you work. After a crash or reboot, open VRM and reopen your apps, or let Windows reopen them at sign-in. VRM places the matching windows on their saved monitors. It matches by app and window title, and can also match a changed title when there is only one saved and one open window for that app. Enable **Start with Windows** in VRM Settings to launch the workspace at sign-in.

If Windows opens or restores an app on the physical projector display, VRM brings its window onto the center desktop. A dialog follows its owner when the owner is on a virtual monitor. Minimized apps get a pane for their next restore. You can move a window to either side and maximize it there.

Click the **VRM workspace** icon in the Windows notification area beside the clock (or under the hidden-icons arrow). Choose **Settings**, **Hide monitors** / **Show monitors**, or **Close VRM**. Use **Hide FPS** or **Show FPS** to toggle the FPS and refresh-rate overlay on all panes. VRM remembers the overlay setting between sessions. Closing the settings window returns it to the tray. Closing VRM, or pressing **Ctrl+Alt+F12**, restores the physical desktop and saved window placements.

Use **Recenter** from the VRM tray menu or the top of **Workspace settings** to make your current head position the neutral position for tracking.

In **Settings → Edit monitor layout**, choose **Add monitor** and accept the frame-rate warning to activate one unused virtual display output. Select the **×** in the upper-right corner of a monitor to remove it. Center stays active as the primary Windows display. Apply any layout edits you want to keep before changing which monitors are active. VRM briefly restarts the projection, reopens the layout editor, and remembers the active monitors and their settings. The persistent setup uses one output per adapter for the first six monitors. It can use spare outputs for layouts of up to nine.

In **Workspace settings**, use **Monitors** to open the layout editor or toggle hinged sides. Use **Visibility** for hiding and revealing monitors, **Background** for wallpaper, and **Startup** for launching VRM with Windows.

Under **Saved layouts**, select **Save current layout** to keep the applied monitor setup. Select a preview to switch layouts. The mint border marks the current layout. Right-click a preview or press **Shift+F10** while it has focus to remove it. A switch that changes Windows display settings briefly restarts projection.

Select **Hinged sides** to attach each side pane to the center pane's nearest vertical edge. The side panes rotate around their seams as the webcam tracks you. Each seam stays vertically centered, including with portrait displays of different heights. In **Edit monitor layout**, drag the center to move the group or drag a corner to resize a pane. Clearing **Hinged sides** restores the saved independent placements and angles.

In **Edit monitor layout**, select a monitor and open **Angle & tracking**. Use **Orbit left/right** and **Orbit up/down** to choose which head movements that monitor follows. Both are enabled by default. Clear both to turn off head tracking for that monitor. Hinged sides still move with the center pane to stay attached. Select **Apply layout** to save each monitor's settings. VRM saves **Snap to grid and monitors** as soon as you toggle it.

In **Edit monitor layout**, select any monitor and adjust **Curvature (degrees)** under **Placement**. Use 0° for a flat monitor or up to 90° for a stronger horizontal curve. The layout preview updates as you adjust the value. Select **Apply layout** to save the curvature for that monitor.

In the same controls, **Picture** fills the space behind the panes with a photo. The picture stays fixed to the physical screen while the panes rotate. VRM centers and crops it to fill the output and remembers a local copy for the next session. Select **Black** to clear it.

Select **Hide monitors** to shrink the panes toward the same bottom-center point on the physical screen over 400 ms. Revealing them reverses the motion back to their configured positions and sizes. The virtual desktops stay connected and a live wallpaper continues playing. A single left click anywhere restores the panes and is consumed by VRM.

Turn on **Camera auto-hide** in Workspace settings to hide the monitors after about three seconds without a face in view. Settings shows whether the camera sees a face and pauses auto-hide while open. Under **Show again**, choose **When I return** to reveal when the camera detects a face, or **Any key or click** to reveal with keyboard or mouse input. When the camera hides the monitors, a notice on the wallpaper shows how to bring them back. You can also choose **Show monitors** from the VRM tray. Both settings are saved, and camera auto-hide starts off by default.

Open **Monitors → Edit monitor layout** to show grid lines and handles over the live desktops and wallpaper on the physical output. Drag the contents of a pane to move it and drag a highlighted corner to resize it. Choose **Fit available space** to find the largest size at the current position that clears the output edges and neighboring monitors. Placement offsets use a percentage of the physical output width or height. Positive values move right or down. Size is a percentage of the monitor's default long edge. The preview follows the pointer before Apply. The head pose is held steady during editing so the handles stay under the pointer. Use the **Placement**, **Angle & tracking**, and **Windows** tabs in the layout panel. **Snap to grid and monitors** aligns pane edges and centers to the 5% grid and neighboring panes. Select a **Frame ratio** to lock the pane's shape, including 21:9, 29:9 and 32:9. VRM fits the Windows desktop inside that shape and adds black bars when the aspects differ. **Match desktop** follows the actual resolution and orientation. The **Angle & tracking** tab controls turn, tilt and roll around the configured pivot. Select **Apply layout** to save, or **Cancel** to discard the draft. The **Windows** tab sets each virtual display's resolution, refresh rate and orientation. **Automatic** matches the center to the output up to 165 Hz and targets 60 Hz for the sides. Select a rate listed for the chosen resolution to override it. Windows X and Y control where the pointer crosses between desktops, in desktop pixels relative to the primary center monitor. Leave X and Y blank for automatic placement. Windows desktops must touch along an edge and cannot overlap. Applying a Windows mode or topology change briefly restarts the projection. Settings are remembered by monitor role.

For a square Windows desktop, select **1024 x 1024**, **1080 x 1080**, or **1440 x 1440** under **Windows → Resolution** and keep **Frame ratio** set to **Match desktop**. To use a square frame with any desktop resolution, select **1:1** under **Placement → Frame ratio**. If the square resolutions are missing on an existing Virtual Display Driver setup, close VRM and run `.\Setup-VrmVirtualDisplays.ps1` to add the modes and restart the virtual adapters.

With Wallpaper Engine running, set a wallpaper for your physical monitor in Wallpaper Engine. In VRM, choose **Workspace settings → Background → Follow Wallpaper Engine**. VRM uses that monitor's wallpaper and follows selection changes within a few seconds. VRM remembers this setting between sessions. To choose a separate wallpaper, use **Browse wallpaper…** and select its `project.json` or media file. Wallpaper Engine's **Open in Explorer** command shows the wallpaper's folder. Choose **Picture** or **Black** to stop following.

VRM captures the wallpaper from a borderless Wallpaper Engine window at up to 1920 pixels wide, matching the physical display's aspect ratio. On Windows 11 build 26100 and newer, VRM requests a 30 FPS limit for this capture. If the animation freezes, check Wallpaper Engine's fullscreen playback rule for Vrm.exe. [Wallpaper Engine command reference](https://help.wallpaperengine.io/en/functionality/cli.html)

To measure the saved layout on the persistent adapters, close VRM and run `.\Start-VrmWebcam.ps1 -PersistentAdapters -VerifyRefresh`. VRM runs moving test windows on every enabled pane for three 60-second rounds, with a side app in the foreground for the third round when sides are enabled. Camera auto-hide pauses during the test. The verifier reads each pane's frame marker from the physical Windows output and reports delivered rates, missing IDs and longest gaps. It also checks center frame IDs at composition. VRM leaves the workspace open and saves projector and verification logs under `bin/measurements`.

The verifier also times each matched frame from the benchmark app's Present call to the Windows desktop update on the physical output. For an instrumented comparison, pass `--compare-desktops` to `benchmarks/desktop/verify.py` when measuring a running projector with logging enabled. This opens an additional reader on the virtual desktop and compares update timestamps for the same source frames at both outputs. Both measurements end before panel scanout.
