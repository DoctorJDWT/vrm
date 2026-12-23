# Physical PC acceptance for VRM Workspace 0.1.2

Use a spare Windows 11 x64 PC, build 26100 or later, with one connected physical monitor, a Direct3D 11 GPU, and a DirectShow webcam at index 0. Use the standard Windows edition with camera/media support. Start with desktop camera access enabled, one physical desktop active, and a user account that can approve driver installation. Record the Windows build, GPU/driver version, monitor model and refresh rate, webcam, and starting Device Manager display adapters. Keep your files saved for the restart tests.

Use the installer, its SHA-256 file, and the matching qualification ZIP from the same build. Check the hash with the following PowerShell command. Compare the filename and hash to the checksum supplied by the release owner through a trusted channel.

~~~powershell
Get-FileHash .\VRM-Workspace-*-win-x64*.exe -Algorithm SHA256
~~~

A build with TEST in the name uses a local test certificate and Windows may identify its publisher as unknown. Use it only on the designated test PC. A public release must show a valid trusted publisher in the Digital Signatures tab. Leave the machine's trusted root store unchanged.

On first driver installation Windows may show a separate publisher prompt after elevation. The bundled Virtual Display Driver 25.7.23 catalog is signed by SignPath Foundation. Record whether Windows requested publisher approval, along with the outcome of cancellation or approval.

| Test | Action | Pass condition |
| --- | --- | --- |
| Clean offline install | On a PC without VRM, Python, .NET SDK, Zig, uv or an existing virtual display driver, disconnect the network and run the installer. Use the default folder. | Setup finishes. Start contains VRM Workspace and Restore physical desktop. No package downloads or developer tools are needed. |
| Camera preflight | Disconnect the webcam, then launch VRM. Reconnect it and launch again. | The first launch gives a camera error and leaves the physical desktop primary. The second requests adapter installation. |
| Canceled setup | Decline the first adapter UAC prompt, then relaunch and approve it. | Cancel leaves the original desktop usable. Retry provisions six virtual adapters. A default layout opens three panes. |
| Basic interaction | Recenter, lean in each direction, open an editor on a pane, drag it across panes, maximize it and type. Hide and reveal the monitors. Close from the tray and launch again. | Tracking follows head movement, clicks and typing reach their intended windows, exit restores the physical desktop, and the second launch uses the existing adapters without elevation. |
| Snipping Tool in Monitor mode | On a side pane use Win+Shift+R. Select a rectangle, cancel, then repeat with a full virtual display. Record a non-sensitive test window, pause, resume and stop. Repeat Win+Shift+S for a screenshot. | Only the native Windows toolbar appears. Start and Cancel remain reachable after selection. Recording controls work and disappear on exit. Check the saved clip for the intended content and any unwanted toolbar. Screenshot selection still works. |
| Physical primary and elevation | With physical primary enabled, request elevation for a trusted Windows app. Cancel once and retry. Switch back to Center primary, relaunch, and verify the saved choice. | A readable Windows prompt appears on the physical primary before any approval. Esc cancels. Projection and pointer recover after returning. Never approve an invisible prompt. |
| Native taskbar | With physical primary, click the Center tray preview, open volume and Wi-Fi, close the flyout and leave the tray. Repeat with Win+A and Ctrl+Alt+F7. | Windows owns each flyout. No repeated pointer jump or stale clip; the shortcut returns from manual handoff. Repeat after a DPI change. |
| Capture handoff | Repeat snip and recording on both primary configurations. Use Ctrl+Alt+F7 during selection, then cancel. Repeat while waking hidden panes. | The toolbar remains visible, the selection matches the saved content and pointer recovery resumes after capture. The physical desktop is not exposed by the capture shortcut. |
| Live device changes | Disconnect and reconnect the camera, then repeat with the monitor. | VRM either resumes or exits with a recoverable diagnostic. After reconnecting the same hardware, the desktop can be restored and a new session starts. |
| Sleep and wake | Place distinct windows on Left, Center and Right. Maximize one and minimize another. Sleep, wake, unlock and repeat. | One workspace returns in the same mode. Head tracking and capture update. Each window returns to its saved pane, including the minimized window when reopened. |
| Hibernate | Repeat the placement test using Hibernate, then power on and sign in. | The workspace rebuilds, tracking responds and the windows return to their saved panes. |
| Shutdown during session | Shut down with windows on different panes. Power on, sign in and launch VRM if automatic startup is off. | The physical desktop recovers. Reopened identifiable applications return to their saved virtual panes. |
| Forced host exit | In Task Manager Details enable Command line. End the installed pythonw.exe whose command line ends in workspace.py, leaving its children running. | The physical display returns as primary, virtual desktops detach, the cursor moves freely, and the tracking and projection children exit. Launch again. |
| Independent recovery | From Start, run Restore physical desktop during an active session. Repeat after disconnecting the webcam. | The active session closes. Recovery works without opening a camera or projector. Running it again on the restored desktop is harmless. |
| Start with Windows | Enable **Settings → General → Startup → Start with Windows** as a standard user after driver setup. Restart, pause on the Windows sign-in screen, then sign in. Repeat with the switch off and with another account that has never enabled it. | Windows shows its usual sign-in screen. Only the opted-in account opens one workspace in its last mode. Record sign-in, host launch, and first visible projection times. |
| Restart during session | Restart Windows while the workspace is active. Sign into the same account. If interrupted shutdown had already restored the desktop, record that outcome as well. | The original physical monitor becomes primary. After recovery, the journal at %LOCALAPPDATA%\VRM\desktop-recovery.json is gone and VRM launches again. |
| Invalid saved profile | Exit VRM, back up %LOCALAPPDATA%\VRM\monitors.json if present, then put a single opening brace in that file. Relaunch. | A temporary default layout opens with a notice. The invalid file remains until you apply a valid layout in settings. |
| Mode changes | Change a side monitor resolution and the center refresh rate to supported modes. Apply, close and reopen. | Successful modes persist and all panes present. Record any Windows rejection, capture startup failure, or lost profile. |
| Repair and upgrade | Close VRM, rerun the same installer, then upgrade a three-adapter installation to the current build. Launch Monitor mode, approve setup, and add monitors through Monitor 6. | The saved profile survives the upgrade, six active desktops use six distinct virtual adapters, and later launches require no approval. Record the installed versions and adapter IDs. |
| Uninstall | Close VRM and remove VRM Workspace from Installed apps. Reboot and inspect Display Settings and Device Manager. | VRM-owned ROOT\VRMWORKSPACE devices and product shortcuts are gone. The original display/GPU remains usable. The shared VC runtime, cached driver package, and user settings can remain. |
| Existing driver | Repeat install and uninstall on a machine with a working original Virtual Display Driver adapter, starting with its desktops detached. | VRM reuses that adapter and creates five owned side adapters. On uninstall the original adapter and its configuration survive. |

## Measure frame delivery

Extract the matching qualification ZIP. In Windows Display Settings choose the physical target rate. Save the layout being qualified, including its monitor count, resolutions and side refresh rates. For the three-monitor baseline use center Automatic or the target rate and 60 Hz sides. To qualify five monitors, enable all five before closing VRM. Run the following command from the extracted kit, substituting the expected center and output refresh rate. The test launches moving markers on every enabled virtual desktop.

~~~cmd
Measure.cmd 60
~~~

Leave the workspace visible and the markers unobscured for three 60-second rounds plus warm-up. Keep the head position steady. Measure.cmd closes the workspace after the verdict. A zero exit code means the requested rounds passed and desktop restoration finished. Logs are under %LOCALAPPDATA%\VRM\measurements. Record the source, projector, and physical-output rates separately. An obscured marker or incomplete sample requires a rerun. This measures desktop presentation and frame delivery. Optical latency requires external instrumentation.

On a 165 Hz output, `Measure.cmd 165 150` scores each measured interval against a 150 FPS Center floor. The log also reports the strict refresh check and any observer loss.

## Return the result

The kit's `build-results.json` records the matching installer SHA-256 and the automated checks run on the build host. Attach it to the physical acceptance results. `Measure.cmd` first checks the installed component inventory and its files against the kit.

For performance trials, compare identical layouts, refresh rates and workloads with each flag set independently. Use VRM_BENCH_TRIPLE_BUFFER=1 with VRM_BENCH_DOUBLE_PRESENT_QUEUE=0 or 1 to compare latency at fixed buffer count. VRM_BENCH_SINGLE_SIDE_BUFFER=1 changes only non-retained virtual sides. VRM_BENCH_CROP_WALLPAPER=1 skips the interior of flat Center on static 8K backgrounds; check borders, movement, hide/reveal and curved fallback. Compare distinct Center frames, side starvation and latency, not just presents. Leave experimental flags unset outside trials. Do not deliberately exhaust system memory.

For each row record Pass, Fail, or Untested, the observed behavior, and the installer SHA-256. Attach the projector and verification logs for each rate and the relevant portion of %LOCALAPPDATA%\VRM\workspace.log for failures. If recovery fails, keep the journal and record the active Windows displays before making manual repairs. Use Win+P or Display Settings to re-enable the original physical display if necessary.
