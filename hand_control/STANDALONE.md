# Standalone NEXUS spatial control

This mode runs as its own console application. It does **not** start the NEXUS
assistant, NEXUS desktop UI, voice system, Ollama, or Windows mouse/keyboard
input. Hand tracking runs in the dedicated MediaPipe environment.

## Launch

From the repository root, double-click `HAND_CONTROL.bat`, or run:

```bat
HAND_CONTROL.bat
```

Optional camera/landmark diagnostic preview:

```bat
HAND_CONTROL.bat --preview
```

The launcher expects the main project environment at `venv\Scripts\python.exe`
and the dedicated MediaPipe environment/model under
`D:\NEXUS_MODELS\hand_control\`.

## Activation and first spatial interactions

- **Right-hand PEACE held for 2 seconds:** activate spatial tracking.
- **PINCH near a virtual panel:** grab that panel.
- **Move while pinching:** move the grabbed panel in camera-relative workspace coordinates.
- **Release the pinch:** leave the panel at its current position.
- Both hands can hold separate panels simultaneously.
- Losing tracking or deactivating releases all held panels.

The first two virtual panels are represented in normalized camera-relative
coordinates. This milestone validates spatial tracking, object ownership,
grab/move/release behaviour, and persistence of panel positions. It does not
yet render the fullscreen holographic workspace or manipulate real Windows
application windows; those are later milestones.

## Stop

Press **Q** in the launcher console or use **Ctrl+C**. The service requests
worker shutdown, then terminates the worker if it does not stop in time.

## Separation boundary

This launcher connects the camera worker to the spatial interaction engine
only. It does not dispatch pointer, click, keyboard, or other desktop actions.
