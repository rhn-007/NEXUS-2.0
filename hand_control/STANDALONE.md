# Standalone Windows desktop control

This mode runs as its own console application. It does **not** start the NEXUS
assistant, NEXUS desktop UI, voice system, or Ollama.

## Launch

From the repository root, double-click `HAND_CONTROL.bat`, or run:

```bat
HAND_CONTROL.bat
```

Optional camera/landmark preview:

```bat
HAND_CONTROL.bat --preview
```

The launcher expects the main project environment at `venv\Scripts\python.exe`
and the dedicated MediaPipe environment/model under
`D:\NEXUS_MODELS\hand_control\`. The camera worker runs in the dedicated
environment; desktop input runs in the main environment.

## Gestures

- **Right-hand PEACE held for 2 seconds:** activate desktop control.
- **Right-hand FIST held for 2 seconds:** deactivate desktop control.
- **Right-hand TWO_FINGER_CURSOR:** move the pointer.
- **PINCH:** one left-click per pinch; release before the next click.
- **OPEN_PALM:** toggle pause/resume.
- **POINT:** record a custom movement gesture; it does not move the pointer.
- **THUMBS_UP:** no action in standalone mode; it is reserved for pending
  confirmations owned by the NEXUS assistant.

The pointer is disabled at startup and after tracking/worker errors. The click
path retains the existing Windows UI Automation target checks and sensitive
control-name block. Only the existing allowlisted custom scroll gestures are
dispatched.

## Stop

Press **Q** in the launcher console or use **Ctrl+C**. The service requests
worker shutdown, then terminates the worker if it does not stop in time.

## Separation boundary

The launcher reuses the hand-control package and the existing guarded Windows
desktop interaction implementation. It does not start or connect to the NEXUS
assistant or UI. The eventual NEXUS integration is a separate later phase.
