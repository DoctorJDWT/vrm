# VRM settings design review

## Findings and changes

- **Monitor setup was split across the panel.** Editing the layout, toggling hinges, and adding or removing a monitor now sit together under **Monitors**. **Edit monitor layout** is the primary action. Hiding and revealing monitors belongs under **Visibility**, followed by **Background** and **Startup**. **Close workspace** has a fixed footer.
- **Windows position labels overlapped their input fields at 150% scaling.** The layout inspector now has a monitor selector and three tabs. **Placement** covers frame ratio, size, and offsets. **Angle & tracking** covers rotation and the two head-tracking axes. **Windows** covers resolution, refresh rate, orientation, and desktop coordinates. Labels and fields use separate grid columns, with one instruction for automatic X and Y placement.
- **Fixed panel coordinates gave long messages and wide buttons limited room.** Camera, wallpaper, and validation messages wrap. Button rows stack when their labels need more width. On shorter outputs, the settings content scrolls while the panel title and the bottom actions stay visible. Keyboard focus brings offscreen controls into view.

## Verification

I rendered the native Tk settings panels at 100%, 150%, and 200% text scaling, including a 640 × 640 output area at 200%. I checked all three editor tabs, the Windows position labels, the background buttons in their stacked layout, focus scrolling to Startup, and a long validation message. I used a local UI harness with a simulated projector, so the captures cover layout and scrolling. Live camera tracking and Windows display reconfiguration were outside that check.

## Screenshots captured

| Capture | What it shows |
| --- | --- |
| [Workspace at 100%](screenshots/workspace-100-percent.png) | Settings hierarchy and close action |
| [Placement at 150%](screenshots/layout-placement-150-percent.png) | Frame ratio, dimensions, offsets, and Best Size |
| [Angle & tracking at 150%](screenshots/layout-angle-tracking-150-percent.png) | Rotation fields and tracking checkboxes |
| [Windows at 150%](screenshots/layout-windows-150-percent.png) | Display mode and coordinate fields |
| [Validation at 150%](screenshots/layout-validation-150-percent.png) | Wrapped error with Apply and Cancel visible |
| [Workspace on a short output at 200%](screenshots/workspace-short-output-200-percent.png) | Scrollable content and a fixed close action |
| [Workspace scrolled at 200%](screenshots/workspace-scrolled-200-percent.png) | Full-width background buttons and keyboard focus on Startup |
| [Windows on a short output at 200%](screenshots/layout-short-output-200-percent.png) | Scrollable fields and a fixed Apply and Cancel footer |


## Layout inspector refinement

Placement groups frame shape and sizing above output position and snapping. Angle & tracking separates rotation from the two head-movement axes. Windows separates display modes from pointer-crossing coordinates. The center monitor shows its fixed desktop origin. Selecting a hinged side explains how to move the group and why rotation is locked.

Native window captures exposed a white curvature field and inconsistent input text sizing at higher DPI. The revised spinbox uses the panel palette, and the editor fields use the same Segoe UI size as their labels. I checked the running Tk inspector with sample displays, including keyboard focus on Desktop Y in a 640 by 640 output at 200% scaling.

| Capture | State |
| --- | --- |
| [Placement at 100%](screenshots/inspector-placement-100.png) | Size, fit, offsets and snap |
| [Placement at 150%](screenshots/inspector-placement-150.png) | Frame and position groups |
| [Angle & tracking at 150%](screenshots/inspector-angle-tracking-150.png) | Rotation and head movement |
| [Windows at 150%](screenshots/inspector-windows-150.png) | Display modes and desktop position |
| [Windows at 200%](screenshots/inspector-windows-200.png) | Keyboard focus and fixed actions on a short output |

## Menu design council

Reviewed the running VRM menus in Monitor, Window, and Hybrid mode on the 4K G7 at 150% Windows scaling. The design direction follows the existing workspace's dark glass, Segoe UI, and shared layout controls.

### Settings organization

Use one Settings window with five task-based destinations. Show the current mode in the header. Remember the last settings destination, and open Workspace on first use. At wider sizes, use a left rail. On a short or narrow output, put a single section selector above the content. Keep the selected section and any commit actions visible while its content scrolls.

| Destination | Controls and behavior |
| --- | --- |
| **Workspace** | Show the current mode, mode switching, Edit layout, and saved layouts. Give presets visible names and a current state. Put Save layout, Rename, and Remove with the presets. Show Import monitor layout in the window-based modes here. Explain a mode switch inline when Windows is about to rearrange desktops. |
| **Displays & performance** | Show the physical output mode and a list of virtual displays. Each row shows its role, configured refresh, and a link to that display's mode settings. Group FPS overlay, FPS priority, priority mode, the configured goal, and the effective target. In Monitor mode, show which display is currently prioritized and its effective cap. Window and Hybrid retain the display status and FPS overlay controls. |
| **Tracking & input** | Group recentering, camera presence, auto-hide and reveal behavior, hand gestures and calibration, and shortcut references. Display hand gestures only in Window and Hybrid. Put the gesture instructions alongside calibration and keep camera status adjacent to auto-hide. |
| **Appearance** | Group Theme and Background separately. Background offers Black, Picture, and Wallpaper Engine. Identify the active background source and show Wallpaper Engine status beside its controls. |
| **General** | Put Start with Windows, recovery information, and the Restore physical desktop entry point here. Keep Close workspace available in the tray. Closing Settings simply dismisses the panel. |

Keep operations on a particular display in its inspector. Retain **Placement** and **Angle & tracking**. Use **Display** for a virtual monitor's resolution, refresh, orientation, and advanced Windows position. Use **Source** for window-zone dimensions, orientation, app assignment, and the main desktop role. Expose the role actions that apply to the selected mode. Label clearly when choosing a virtual home changes the workspace to Hybrid mode. Keep add and remove next to the display selector and preserve the fixed **Apply layout** and **Cancel** footer.

Keep the **tray menu** to Settings, Recenter, Show or hide workspace, Show or hide FPS, and Close workspace. The picker owns live app selection. Give it a stable heading, the target zone, a visible keyboard selection, and a persistent **Windows desktop** choice where assigning it is allowed.

### Must fix

- **Make text and controls independent of the backdrop.** Desktop text shows through the Performance controls, and the layout grid crosses labels and fields. Keep glass in the header and perimeter. Use an opaque or contrast-controlled content surface for forms, lists, menus, and keyboard focus indicators. The Tk panel currently applies opacity to the entire window. [Performance capture](screenshots/menu-council-performance-follow.png) · [Display inspector capture](screenshots/menu-council-monitor-layout-windows.png) · [Tk panel](prototypes/webcam/glass_panel.py)
- **Use one clear commit model for FPS priority.** The current goal needs Apply while choosing the priority mode takes effect immediately. Keep both in one **Apply performance settings** action. Separately show the saved goal and the effective target, for example a goal of 165 FPS with an active Left display that targets 60 FPS. Use a labeled switch for enabling adaptive FPS and a numeric input with an FPS unit. [Performance capture](screenshots/menu-council-performance-center.png) · [Settings code](prototypes/webcam/desktop_session.py)
- **Carry Windows high contrast through the full interface.** WinForms already uses system colors in its theme helper. The Tk settings and inspector use a fixed palette, and the tray and picker should be checked alongside them. Use an opaque system-color treatment with visible selected and keyboard-focus states. Check 4.5:1 for ordinary text and 3:1 for large text and visible control boundaries on supported backgrounds. [WinForms theme](WorkspaceTheme.cs) · [Tk theme](prototypes/webcam/monitor_settings.py)

### Should fix

- **Replace the long mixed settings page with the destination map above.** Window and Hybrid currently put mode switching, geometry, app placement, camera controls, Wallpaper Engine, and startup in the same vertical scroll. The mode header and five destinations put each control in a predictable place across modes. [Window settings](screenshots/menu-council-window-settings.png) · [Hybrid settings](screenshots/menu-council-hybrid-settings.png)
- **Use Dark glass as the default and offer Solid dark.** Keep the current charcoal and mint palette and Segoe UI. Reserve mint for the current selection and the primary action. Define the surface, field, text, accent, disabled, error, and focus colors together so Tk and WinForms menus agree. Windows high contrast takes precedence. Defer a separate light palette until the two dark treatments have been validated. [Tray menu](screenshots/menu-council-tray-menu.png) · [App picker](screenshots/menu-council-app-picker.png)
- **Preserve a consistent keyboard path between surfaces.** Keep focus in the opened section or dialog, return it to the launcher when dismissing, and keep Apply and Cancel reachable on a short output. Give the app picker a text and outline selection treatment alongside its existing arrow keys, Enter, and Escape. [App picker code](ZonePicker.cs) · [Layout editor](prototypes/webcam/monitor_settings.py)

### Could improve

Add a compact theme preview using a bright and a dark backdrop, and show shortcut hints on demand in the app picker. Add search to the picker if multiple rows make frequent apps hard to find.

### Implementation order and verification

1. Add the five Settings destinations and the contextual inspector controls. Map existing saved values to the new controls and check mode switches, preset actions, and keyboard navigation.
2. Fix the opaque content surfaces and unify the theme states. Check the settings window, inspector, picker, and tray with dark and bright wallpaper at 100%, 150%, and 200% scaling, including a short output and Windows high contrast.
3. Apply the FPS group in one action and verify the visible role, configured Hz, effective target, and live focus change using Center at 165 Hz and a side at 60 Hz. Check a fresh profile, an upgraded profile, and reopening Settings.

The review observed the native UI at 150%. The earlier inspector captures provide examples of 100% and 200% behavior. Full current high-contrast, screen-reader, and short-output qualification remains to be run.

### Screenshots captured

| Surface | Captures |
| --- | --- |
| Workspace settings | [Monitor](screenshots/menu-council-monitor-settings.png), [Window](screenshots/menu-council-window-settings.png), [Hybrid](screenshots/menu-council-hybrid-settings.png) |
| FPS priority | [Always prioritize Center](screenshots/menu-council-performance-center.png), [Follow the active app](screenshots/menu-council-performance-follow.png) |
| Monitor layout | [Placement](screenshots/menu-council-monitor-layout-placement.png), [Angle & tracking](screenshots/menu-council-monitor-layout-angle-tracking.png), [Windows](screenshots/menu-council-monitor-layout-windows.png) |
| Window layout | [Placement](screenshots/menu-council-window-layout-placement.png), [Angle & tracking](screenshots/menu-council-window-layout-angle-tracking.png), [Window](screenshots/menu-council-window-layout-window.png) |
| Hybrid layout | [Placement](screenshots/menu-council-hybrid-layout-placement.png), [Angle & tracking](screenshots/menu-council-hybrid-layout-angle-tracking.png), [Window](screenshots/menu-council-hybrid-layout-window.png) |
| Other menus | [Tray](screenshots/menu-council-tray-menu.png), [App picker with demo windows](screenshots/menu-council-app-picker.png). These two captures are from the preceding UI pass. |

## Settings and menu polish

- **Compact Settings could stay transparent.** The reveal check now measures the full content frame, including the section selector. On narrow outputs the title and footer labels shorten so they fit at higher scaling. The selector and footer remain visible while the content scrolls.
- **Short pages had unused space and the navigation competed with commit actions.** Settings now sizes to the selected section, with room for the side rail when it is visible. The rail uses a subdued mint selection. **Apply performance settings** and **Apply layout** use the stronger mint treatment.
- **Performance status was easy to scroll past.** The current target and saved Center goal sit above the controls as separate readouts. The display list separates each role from its resolution and refresh rate, with its settings button on the same row.
- **The inspector and tray needed clearer groups.** Inspector tab borders use the panel palette. The tray separates settings and recentering, visibility controls, and restart and close.

### Native captures

| Capture | Verification |
| --- | --- |
| [General at 150%](screenshots/settings-redesign/after-polish-general.png) | Short page and navigation selection |
| [Displays & performance at 150%](screenshots/settings-redesign/after-polish-displays.png) | Saved goal, live target, display rows |
| [Compact Settings at 200%](screenshots/settings-redesign/polish-200-compact.png) | 600 × 610 output bounds, visible selector and footer |
| [Display inspector at 150%](screenshots/settings-redesign/polish-display-inspector.png) | Selected tab and monitor actions |
| [System tray](screenshots/settings-redesign/polish-tray.png) | Action groups in a live Window session |

The Tk captures use a native UI harness with sample display modes and FPS values. Windows High Contrast and screen-reader behavior remain open for live verification.

### Inspector regression checks, November 30

The layout tests opened the production monitor and window-zone inspectors with a supplied Windows High Contrast palette. Both created their removable-zone controls and drew selected and unselected outlines in the requested colors. A separate test opened an inspector on a private Windows desktop and sent Tab, Shift+Tab and Space to mapped Tk controls. An invalid size returned keyboard focus to its field with an error. Correcting it and activating Apply committed the draft. These runs used the existing Windows user theme and did not exercise a screen reader. [Inspector tests](prototypes/webcam/test_layout_editor.py)
