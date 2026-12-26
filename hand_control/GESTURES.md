# NEXUS movement gestures

> Applies to the older `HandControlController` only. The current two-hand mode and
> its gestures are described in [STANDALONE.md](STANDALONE.md).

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

## Swipe and two-hand events (detection only)

These are published in worker snapshots; no desktop action is attached.

- `swipe_left`, `swipe_right`, `swipe_up`, `swipe_down`: a quick straight hand
  movement. Let the hand rest briefly before the next swipe. Cursor, pinch and
  point poses never swipe.
- `two_hands_open`: both palms open and still for half a second.
- `zoom_in` / `zoom_out`: both palms open, moving apart or together. Pause
  before the next zoom.

Swipe directions are from your point of view. If your right hand is reported
as "Left", set `NEXUS_HAND_MIRROR=1`; the cursor keeps the same direction.

Test without any desktop actions:

```
D:\NEXUS_MODELS\hand_control\venv\Scripts\python.exe hand_control_live_test.py
```

## Safety behaviour

- A hand that has just appeared must hold the cursor pose briefly before the pointer moves.
- After a pinch or scroll, relax the hand before using a fist or the right-click pose.
- After leaving the zoom diamond, relax both hands before the next action.
- If the camera disconnects, hand control releases everything and keeps trying to
  reopen it. Activate again with the peace sign once it returns.
