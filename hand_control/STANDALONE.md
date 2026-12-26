# NEXUS Hand Intelligence

Two-hand control of Windows and NEXUS panels at the same time.

**Status:** covered by automated tests with a fake desktop. **Not yet run with a
real camera or on real Windows.** Use the live test list below.

## Run

```bat
HAND_CONTROL.bat                 :: Windows + panels
HAND_CONTROL.bat --spatial-only  :: panels only, never touches Windows
HAND_CONTROL.bat --preview       :: also show the camera/landmark window
```

Inside NEXUS (`python main.py`), type or say `hand control on`, `hand control off`
or `hand control status`. **Stop at any time:** Ctrl+Alt+H, the Stop button,
closing the control window, or a right-hand fist held for 2 seconds.

## Gestures (either hand unless stated)

| Gesture | Action |
|---|---|
| Right-hand PEACE, 2 s | Activate |
| Right-hand FIST, 2 s | Deactivate |
| Two fingers together | Move the Windows cursor |
| Pinch and let go | Click (twice quickly: double-click) |
| Pinch and move | Drag |
| Pinch and hold still 0.8 s | Click-and-hold |
| Three fingers, 0.5 s | Right-click |
| Point (one finger) and move | Scroll, vertical or horizontal |
| Pinch a window title bar and move | Move the window |
| Pinch a window corner and move | Resize the window |
| Pinch a panel | Move it; twist the wrist to rotate |
| Pinch a panel's corner dot | Resize it |
| Open palm | Release |
| Open-palm swipe left / right | Switch window |
| Open-palm swipe up / down | Maximise / restore or minimise |

Right-click and scroll poses can be changed in settings.

## Which target gets a pinch

1. A panel under the hand (panels are drawn above every window).
2. Otherwise the window under the hand.
3. Otherwise the desktop or taskbar.

The choice is made once and kept until release. A target held by one hand cannot
be taken by the other. Windows has one mouse pointer, so one hand at a time can
click or drag; the other can still move or resize windows and panels, or scroll.

## Safety

- A lost hand, stalled camera, deactivation or Stop releases everything. A file
  drag is aborted with Escape first.
- After a cancel the hand must leave its pose before it can act again. A
  momentary misread does not count: relaxing or changing pose for about a
  tenth of a second is enough.
- Point must be held briefly before it scrolls, and not straight after a pinch.
- A pinch released while the hand is out of view does not click.
- While one hand is moving the cursor, the other cannot right-click.
- Clicking a control on NEXUS's sensitive list (or one Windows cannot name) needs
  a second pinch within 4 seconds. Right-click menus and drop targets are not checked.
- Windows running as administrator ignore hand input.

## Calibration and settings

In the control window press **Calibrate**, hold the right hand at the top-left of
a comfortable reach, press again, move to bottom-right, press again (use the
mouse). Settings are saved in `%APPDATA%\NEXUS\hand_settings.json`.

## Modules

`pipeline.py` (tracking; the only place the image is mirrored), `dispatcher.py`
(ownership and routing), `latest_frame.py` (newest camera frame only), `spatial.py` (panels), `windows_backend.py` (Win32),
`filters.py`, `settings.py`, `host.py` (service, no UI), `spatial_view.py` (Qt).

## Live test list

Tick only what you have actually done.

1. [ ] Both hands show the correct label; markers move the same way as your hands.
2. [ ] Peace 2 s activates, fist 2 s deactivates, Ctrl+Alt+H stops.
3. [ ] Move, resize and rotate a panel; overlap two panels and check the top one is taken.
4. [ ] Two panels at once, one per hand.
5. [ ] Cursor, click, double-click, right-click, drag a test file, scroll both ways.
6. [ ] Move and resize a Notepad window; try Chrome and File Explorer title bars.
7. [ ] Swipes: switch, maximise, restore, minimise.
8. [ ] Panel in one hand while the other moves the cursor; then a window in each hand.
9. [ ] Take a hand out of view while dragging, then bring it back.
10. [ ] Stop and start again; unplug the camera; close the app while pinching.
11. [ ] Note the FPS shown in the control window.
12. [ ] Second monitor, and display scaling above 100%.

## Known limits

- Not built into a NEXUS desktop window: this branch has none. `host.py` and the
  widgets in `spatial_view.py` are ready to be embedded.
- Panels appear on the primary monitor only. No per-monitor calibration.
- Cursor sensitivity also affects panel movement.
- Drawn (path) gestures from `GESTURES.md` are not used by this mode.
