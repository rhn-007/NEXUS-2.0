# NEXUS movement gestures

NEXUS adapts Jarvis's grid-based movement recognition to MediaPipe fingertip
coordinates and the existing Windows hand-control controller.

## Drawing a gesture

1. Activate hand control with the existing right-hand PEACE activation gesture.
2. Hold a single-index POINT pose with the right hand.
3. Draw a clear path in the camera view.
4. Change to another recognised pose to finish the path.
5. NEXUS encodes the path as an eight-direction sequence and compares it with
   the saved gesture profiles.

POINT is a drawing mode only. It does not move the desktop cursor. Existing
TWO_FINGER_CURSOR, PINCH, OPEN_PALM, THUMBS_UP, PEACE and FIST meanings remain
unchanged.

## Gesture profiles

Profiles are stored outside the repository at
`%APPDATA%\NEXUS\hand_gestures.json` on Windows. This keeps personal gesture
definitions across Git updates.

The profile library currently allows two safe actions: `scroll_up` and
`scroll_down`. Gesture profiles cannot contain shell commands or arbitrary
Python. The library exposes `list_profiles()`, `add()`, `update()`,
`delete()` and `match()` for a future NEXUS settings panel.

Example:

```python
from hand_control.config import GESTURE_LIBRARY_PATH
from hand_control.gesture_library import GestureLibrary

library = GestureLibrary(GESTURE_LIBRARY_PATH)
library.add("Scroll down", "E-S", "scroll_down")
print(library.list_profiles())
```

## Debug visualisation

Run the existing live debug mode to see the recorded POINT path and its
encoded direction sequence. A path is only executed when it matches a saved
profile above the confidence threshold and is not ambiguous with another
profile.

The current branch provides the recognition and profile-storage backend. A
dedicated in-app add/edit/delete settings screen is not wired into this
branch yet.
\n\n## Gesture Settings UI\n\nUse the GESTURES workspace in the NEXUS desktop app to start the camera, activate with right-hand PEACE, record a right-hand POINT path, preview its encoded sequence, save a name/action, and manage profiles. For a focused test, run `venv\\Scripts\\python.exe -m desktop.gesture_settings` from the repository root.\n