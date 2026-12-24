# Standalone NEXUS spatial control

This mode runs as its own fullscreen workspace. It does **not** start the NEXUS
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
`D:\NEXUS_MODELS\hand_control\`. The fullscreen workspace is rendered with
the main environment's PySide6 installation.

## Activation and spatial interactions

- **Right-hand PEACE held for 2 seconds:** activate spatial tracking.
- **PINCH near a virtual panel:** grab that panel.
- **Move while pinching:** move the grabbed panel in camera-relative workspace coordinates.
- **Release the pinch:** leave the panel at its current position.
- Both hands can hold separate panels simultaneously.
- Losing tracking or deactivating releases all held panels.
- Press **Q** or **Esc** in the fullscreen workspace to exit.

The workspace renders two floating panels and tracked hand positions. This
first milestone validates camera-relative spatial tracking, object ownership,
grab/move/release behaviour, and panel-position persistence. The panels are
currently virtual NEXUS objects; manipulating real Windows application
windows, 3D depth interactions, resizing, and rotation are later milestones.

## Separation boundary

This launcher connects the camera worker to the spatial interaction engine
and fullscreen renderer only. It does not dispatch pointer, click, keyboard,
or other desktop actions.
