"""One owner for every hand interaction: NEXUS panels and Windows.

Each hand has at most one interaction. Its target is chosen once, when it
starts, and never changes until it is released or cancelled.

Target selection for a new pinch:
  1. A NEXUS panel under the hand (the overlay draws panels above all windows).
     If the other hand owns that panel, nothing happens.
  2. Otherwise the Windows window under the hand.
  3. Otherwise the desktop or taskbar.

Windows has one mouse pointer, so only one hand can click or drag with it at a
time. Window moving and resizing use window APIs and work with either hand.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import math
import threading
import time

from .filters import OneEuroFilter2D, RotationTracker
from .settings import HandSettings
from .spatial import PanelScene

SIDES = ("Right", "Left")
POINTER_POSES = ("two_finger_cursor",)
STALL_SECONDS = 0.5          # no camera frames for this long cancels everything
JUMP_LIMIT = 0.2             # camera-space jump that means "not the same hand"
DOUBLE_CLICK_SECONDS = 0.6
# Cursor filter cutoff (Hz) while the hand is still, at smoothing 0 and 1, and
# how fast it opens with speed (camera widths per second).
# A higher still cutoff reduces cursor lag; One Euro filtering still increases it with speed.
CUTOFF_LIGHT, CUTOFF_HEAVY, SPEED_GAIN = 8.0, 2.0, 28.0
RESUME_RADIUS = 0.08         # a hand returning this close keeps its filter history
SAME_HAND_RADIUS = 0.1       # a "new" hand this close to a lost one is that hand
RECOVERY_SECONDS = 2.0       # an action pose lost this recently must be dropped first
RECOVERY_FRAMES = 3          # unrecognised frames tolerated while a held hand returns
REARM_SECONDS = 0.095        # ~0.1 s out of a blocked pose counts as letting go
FIST_MINIMIZE_SECONDS = 0.35  # require a deliberate, briefly held fist
SCROLL_HOLD_SECONDS = 0.15   # point must last this long, so passing through it is safe
SCROLL_STEP_FACTOR = 0.018   # was 0.03: start scrolling with less hand travel
ZOOM_STEP_DISTANCE = 0.018   # normalized hand-separation change per app zoom step
MAX_ZOOM_STEPS_PER_FRAME = 2
PINCH_SCROLL_LOCKOUT = 0.4   # no new scroll this soon after a pinch
MAX_NOTCHES = 3              # wheel notches per frame; the excess is discarded
SWIPE_REPEAT_SECONDS = 0.8
CONFIRM_SECONDS = 4.0
NEAR_PIXELS = 40
EDGE_SNAP_PIXELS = 4.0
MIN_WINDOW = (240, 160)


@dataclass
class Interaction:
    hand: str
    target_id: object
    target_type: str           # panel | window | desktop | taskbar
    kind: str                  # move resize pending drag hold window_move window_resize scroll
    start_point: tuple         # desktop pixels
    start_object: object       # SpatialPanel copy, or window rectangle
    started: float
    offset: tuple = (0.0, 0.0)
    rotation: RotationTracker | None = None
    zone: str = "client"
    state: str = "active"      # active | paused
    recovering: int = 0        # unrecognised frames still tolerated after a dropout
    scroll_axis: str | None = None
    scrolled: tuple = (0.0, 0.0)


class _Hand:
    def __init__(self, settings):
        cutoff = CUTOFF_LIGHT * (CUTOFF_HEAVY / CUTOFF_LIGHT) ** settings.movement_smoothing
        self.filter = OneEuroFilter2D(cutoff, SPEED_GAIN)
        self.raw = None
        self.suspect = None            # an unconfirmed large jump
        self.locked = None             # pose a disarmed hand has to drop
        self.pose_point = None         # where the hand was when this pose began
        self.pinch_at = -math.inf      # last frame that showed a pinch
        self.point = None
        self.gesture = "unknown"
        self.pose_since = 0.0
        self.pose_frames = 0
        self.other_frames = 0
        self.lost_frames = 0
        self.armed = True
        self.fired = None              # the pose that has already acted


class InteractionDispatcher:
    def __init__(self, scene=None, desktop=None, settings=None, *, clock=time.monotonic):
        self.scene = scene or PanelScene()
        self.desktop = desktop            # None = virtual panels only
        self.settings = (settings or HandSettings()).validated()
        self._clock = clock
        self._lock = threading.RLock()
        self._screens = None
        self._reset_tracking()
        self.message = ""
        self.last_event = None
        self.last_state = self._build_state(False)

    # ---- lifecycle (service controller interface) -------------------
    def start(self):
        with self._lock:
            self.cancel_all("restarted")
            self._reset_tracking()
            self._screens = None

    def stop(self, timeout=2.0):
        with self._lock:
            self.cancel_all("stopped")
            self._hands.clear()
            self.last_state = self._build_state(False)
        return True

    def _reset_tracking(self):
        self._hands: dict[str, _Hand] = {}
        self.interactions: dict[str, Interaction] = {}
        self._pointer_owner = None
        self._button_down = getattr(self, "_button_down", False)
        self._rearm = {}             # side -> until when it must drop its pose
        self._last_swipe = None      # (time, event)
        self._last_timestamp = None  # camera capture time of the last frame
        self._last_cursor = None
        self._last_click = None      # (time, point)
        self._confirm = None         # (time, point, label)
        self._last_release = -10.0
        self._last_time = None
        self._last_frame = None
        self._active = False
        self._seen_snapshot = False
        self._zoom_distance = None
        self._zoom_accumulator = 0.0
        self._zoom_active = False
        self._zoom_frames = 0

    def apply_settings(self, settings):
        with self._lock:
            self.cancel_all("settings changed")
            self.settings = settings.validated()
            self._rearm.update(dict.fromkeys(self._hands, math.inf))
            self._hands.clear()
            self._screens = None

    def watchdog(self, now=None):
        """Release everything if camera frames stop arriving."""
        # Never block the UI thread while an action is in progress.
        if not self._lock.acquire(blocking=False):
            return
        try:
            now = self._clock() if now is None else now
            self._release_stuck_button()
            if self._last_frame is not None and now - self._last_frame > STALL_SECONDS:
                self._last_frame = None
                self.cancel_all("camera stalled")
                self.last_state = self._build_state(False)
        finally:
            self._lock.release()

    def _button(self, down):
        if down:
            self._button_down = True     # assume pressed even if the call fails
            self.desktop.button(True)
        else:
            self.desktop.button(False)
            self._button_down = False

    def _release_stuck_button(self):
        """Retry a button-up that Windows rejected (lock screen, UAC prompt)."""
        if self._button_down and not self._mouse_user():
            try:
                self._button(False)
            except Exception as error:
                self.message = f"Could not release the mouse button yet: {error}"

    def cancel_all(self, reason="cancelled"):
        with self._lock:
            for side in tuple(self.interactions):
                self._cancel(side, reason)
            self._pointer_owner = None
            self._reset_zoom()
            for hand in self._hands.values():
                hand.armed = False

    # ---- coordinates --------------------------------------------------
    def _geometry(self):
        """(primary rect, mapped rect) in desktop pixels as (x, y, w, h)."""
        if self._screens is None:
            if self.desktop is None:
                primary = virtual = (0, 0, int(1000 * self.scene.aspect), 1000)
            else:
                primary, virtual = self.desktop.screens()
                self.scene.aspect = primary[2] / primary[3]
            self._screens = (primary, virtual if self.settings.all_monitors else primary)
        return self._screens

    def map_to_desktop(self, x, y):
        """Camera position (user view, 0..1) to desktop pixels."""
        s = self.settings
        _, (left, top, width, height) = self._geometry()

        def axis(value, low, high):
            value = (value - (low + high) / 2) / (high - low) * s.cursor_sensitivity + 0.5
            return min(1.0, max(0.0, value))

        return (left + axis(x, s.left, s.right) * (width - 1),
                top + axis(y, s.top, s.bottom) * (height - 1))

    def _norm(self, point):
        """Desktop pixels to primary-screen fractions (panel and overlay space)."""
        left, top, width, height = self._geometry()[0]
        return (point[0] - left) / (width - 1), (point[1] - top) / (height - 1)

    # ---- frame processing --------------------------------------------
    def update(self, snapshot, now=None):
        with self._lock:
            self.last_event = None
            now = self._clock() if now is None else float(now)
            try:
                self._release_stuck_button()
                self._update(snapshot, now)
            except Exception as error:  # never leave a button held after a fault
                self.message = f"Interaction error: {type(error).__name__}: {error}"
                self.cancel_all(self.message)
            self.last_state = self._build_state(self._active)
            return self.last_state

    def _update(self, snapshot, now):
        if snapshot is None or not snapshot.running or snapshot.error:
            self._active = False
            self.cancel_all("tracking stopped")
            self._hands.clear()
            return
        dt = 1 / 30 if self._last_time is None else now - self._last_time
        stalled = self._last_frame is not None and now - self._last_frame > STALL_SECONDS
        self._last_time = self._last_frame = now
        if stalled:
            self.cancel_all("camera stalled")
        # Filter by when frames were captured; arrival times bunch up in the pipe.
        stamp = snapshot.timestamp
        if stamp is not None and self._last_timestamp is not None and stamp > self._last_timestamp:
            frame_dt = stamp - self._last_timestamp
        else:
            frame_dt = dt
        self._last_timestamp = stamp

        was_active, self._active = self._active, bool(snapshot.activation.active)
        if self._active and not was_active and self._seen_snapshot:
            # The activation pose must be dropped before it can do anything.
            for hand in self._hands.values():
                hand.armed = False
            self._screens = None
        self._seen_snapshot = True

        positions = {
            side: (float(x), float(y)) for side, x, y, _z in snapshot.hand_positions
            if side in SIDES and math.isfinite(x) and math.isfinite(y)
            and 0.0 <= x <= 1.0 and 0.0 <= y <= 1.0
        }
        gestures = {d.handedness: d.gesture.value for d in snapshot.detections}
        detections = {d.handedness: d for d in snapshot.detections}
        angles = dict(snapshot.hand_angles)

        for side in tuple(self._hands):
            if side not in positions:
                self._lose(side, now)
        seen = [side for side in SIDES if side in positions and self._see(
            side, positions[side], gestures.get(side, "unknown"), now, frame_dt)]

        if not self._active:
            self.cancel_all("hand control inactive")
            return
        if self._update_zoom(snapshot, detections, seen):
            return
        for side in seen:
            self._act(side, angles.get(side), now, frame_dt)
        if len(seen) == len(positions):
            self._swipes(snapshot.motion_events, now)

    @staticmethod
    def _diamond_hand(details):
        """A hand forms one corner of the diamond with thumb and index extended."""
        return bool(
            details.get("thumb") and details.get("index")
            and not any(details.get(name, False) for name in ("middle", "ring", "pinky"))
        )

    def _reset_zoom(self):
        self._zoom_distance = None
        self._zoom_accumulator = 0.0
        self._zoom_active = False
        self._zoom_frames = 0

    def _end_zoom(self):
        """Leaving the diamond must not turn straight into a click or minimize."""
        if self._zoom_active:
            for hand in self._hands.values():
                hand.armed = False
        self._reset_zoom()

    @staticmethod
    def _valid_diamond(points):
        """Accept a convex, roughly rhombus-shaped quadrilateral of four tips."""
        if len(points) != 4:
            return False
        if any(
            len(point) != 2
            or not all(math.isfinite(float(value)) for value in point)
            or not all(0.0 <= float(value) <= 1.0 for value in point)
            for point in points
        ):
            return False
        cx = sum(point[0] for point in points) / 4
        cy = sum(point[1] for point in points) / 4
        ordered = sorted(points, key=lambda point: math.atan2(point[1] - cy, point[0] - cx))
        sides = [
            math.dist(ordered[index], ordered[(index + 1) % 4])
            for index in range(4)
        ]
        if min(sides) < 0.025 or max(sides) / min(sides) > 2.5:
            return False
        crosses = []
        for index in range(4):
            a, b, c = ordered[index], ordered[(index + 1) % 4], ordered[(index + 2) % 4]
            crosses.append(
                (b[0] - a[0]) * (c[1] - b[1])
                - (b[1] - a[1]) * (c[0] - b[0])
            )
        if not (all(value > 1e-4 for value in crosses)
                or all(value < -1e-4 for value in crosses)):
            return False
        diagonal_a = math.dist(ordered[0], ordered[2])
        diagonal_b = math.dist(ordered[1], ordered[3])
        return (
            min(diagonal_a, diagonal_b) >= 0.04
            and max(diagonal_a, diagonal_b) / min(diagonal_a, diagonal_b) <= 2.8
        )

    def _update_zoom(self, snapshot, detections, seen):
        """Send app-level Ctrl+Plus/Minus while both hands hold the diamond pose.

        The focused application receives the shortcut, so it zooms its own
        content rather than invoking Windows Magnifier. The hand-separation
        delta is accumulated, stationary holds do not repeat, and large
        one-frame jumps are discarded to avoid accidental zoom bursts.
        """
        if (self.desktop is None or not self.settings.windows_enabled
                or self.interactions or set(seen) != set(SIDES)
                or not self._valid_diamond(snapshot.diamond_points)
                or any(side not in detections for side in SIDES)
                or not all(self._diamond_hand(detections[side].details) for side in SIDES)):
            self._end_zoom()
            return False

        mapped_left, mapped_top, mapped_width, mapped_height = self._geometry()[1]
        left_point = self._hands["Left"].point
        right_point = self._hands["Right"].point
        left = ((left_point[0] - mapped_left) / (mapped_width - 1),
                (left_point[1] - mapped_top) / (mapped_height - 1))
        right = ((right_point[0] - mapped_left) / (mapped_width - 1),
                 (right_point[1] - mapped_top) / (mapped_height - 1))
        distance = math.dist(left, right)
        if not 0.06 <= distance <= 1.0:
            self._end_zoom()
            return False

        self._zoom_frames += 1
        if self._zoom_frames < self.settings.grab_confirm_frames:
            return True              # one diamond-looking frame is not a pose yet
        self._zoom_active = True
        if self._zoom_distance is None:
            self._zoom_distance = distance
            self._zoom_accumulator = 0.0
            self.message = "App zoom ready"
            return True

        delta = distance - self._zoom_distance
        self._zoom_distance = distance
        if abs(delta) > JUMP_LIMIT:
            # A tracking discontinuity must never become a sudden zoom command.
            self._zoom_accumulator = 0.0
            return True
        if abs(delta) < 1e-5:
            return True

        self._zoom_accumulator += delta
        steps = int(abs(self._zoom_accumulator) / ZOOM_STEP_DISTANCE)
        if not steps:
            return True

        direction = 1 if self._zoom_accumulator > 0 else -1
        steps = min(MAX_ZOOM_STEPS_PER_FRAME, steps)
        if abs(self._zoom_accumulator) >= (MAX_ZOOM_STEPS_PER_FRAME + 1) * ZOOM_STEP_DISTANCE:
            self._zoom_accumulator = 0.0
        else:
            self._zoom_accumulator -= direction * steps * ZOOM_STEP_DISTANCE

        keys = ("ctrl", "shift", "plus") if direction > 0 else ("ctrl", "minus")
        for _ in range(steps):
            self.desktop.keys(*keys)
        self.message = "App zoom in" if direction > 0 else "App zoom out"
        return True

    def _lose(self, side, now):
        hand = self._hands[side]
        hand.lost_frames += 1
        hand.suspect = None
        current = self.interactions.get(side)
        if current:
            current.state = "paused"
        if self._pointer_owner == side and not current:
            self._pointer_owner = None
        if hand.lost_frames > self.settings.tracking_grace_frames:
            if current:
                self._cancel(side, "tracking lost")
                self._rearm[side] = math.inf
            elif not hand.armed or hand.gesture in self._action_poses():
                self._rearm[side] = now + RECOVERY_SECONDS
            if self._pointer_owner == side:
                self._pointer_owner = None
            del self._hands[side]

    def _action_poses(self):
        return ("pinch", "fist", self.settings.scroll_gesture, self.settings.right_click_gesture)

    def _see(self, side, raw, gesture, now, dt):
        """Track one detected hand. False means do not act on this frame."""
        hand = self._hands.get(side)
        if hand is None:
            hand = self._hands[side] = _Hand(self.settings)
            relabelled = any(
                other is not hand and other.lost_frames and other.raw is not None
                and math.dist(raw, other.raw) <= SAME_HAND_RADIUS
                for other in self._hands.values())
            hand.armed = now > self._rearm.pop(side, -math.inf) and not relabelled
        jumped = False
        if hand.raw is not None and math.dist(raw, hand.raw) > JUMP_LIMIT:
            # One wild frame is usually a tracking glitch: wait for a second
            # frame in the same place before believing the hand moved there.
            if hand.suspect is None or math.dist(raw, hand.suspect) > JUMP_LIMIT:
                hand.suspect = raw
                return False
            jumped = True
        hand.suspect = None
        returned = hand.lost_frames > 0
        if jumped:
            self._cancel(side, "hand position jumped")
            hand.armed = False
        if returned:
            # Time spent out of view is not time spent holding a pose.
            hand.pose_since, hand.pose_frames = now, 0
        reset = jumped or hand.raw is None \
            or (returned and math.dist(raw, hand.raw) > RESUME_RADIUS)
        if reset:
            hand.filter.reset()
        x, y = hand.filter(raw, dt) if self.settings.movement_smoothing > 0 else raw
        previous = hand.point
        hand.point = self._follow(None if reset else previous, self.map_to_desktop(
            min(1.0, max(0.0, x)), min(1.0, max(0.0, y))))
        current = self.interactions.get(side)
        if current and current.state == "paused":
            moved = previous is None or math.dist(hand.point, previous) > NEAR_PIXELS * 2
            if current.kind == "pending":
                # Resuming past the drag threshold would start a drag at once.
                threshold = self.settings.drag_threshold * self._geometry()[0][3]
                moved = math.dist(hand.point, current.start_point) > threshold
            if current.kind in ("pending", "drag", "hold") and moved:
                # A mouse drag cannot be re-based, so do not jump it.
                self._cancel(side, "tracking lost during drag")
                hand.armed = False
            else:
                self._reanchor(current, hand)
        hand.raw, hand.lost_frames = raw, 0
        if gesture != hand.gesture:
            hand.gesture, hand.pose_since, hand.pose_frames = gesture, now, 0
        if hand.pose_frames == 0 or reset:
            hand.pose_point = hand.point
        hand.pose_frames += 1
        if gesture == "pinch":
            hand.pinch_at = now
        self._rearm_if_released(hand, now)
        return True

    def _rearm_if_released(self, hand, now):
        """Let the hand act again once it has clearly left the blocked pose."""
        gesture = hand.gesture
        if not hand.armed and hand.locked is None and gesture != "unknown":
            hand.locked = gesture
        other_action = gesture in self._action_poses() and gesture != (hand.locked or hand.fired)
        if gesture == "unknown" or (other_action and (hand.locked or hand.fired)):
            # A single misread frame is not letting go.
            released = hand.pose_frames >= 2 and now - hand.pose_since >= REARM_SECONDS
        else:
            released = gesture not in self._action_poses() \
                and hand.pose_frames >= self.settings.release_confirm_frames
        if released:
            hand.armed, hand.fired, hand.locked = True, None, None

    def _follow(self, held, target):
        """Trailing dead zone: ignore tremor without moving in visible steps."""
        left, top, width, height = self._geometry()[1]
        radius = self.settings.movement_deadzone * height
        if held is None or radius <= 0:
            return target
        distance = math.dist(target, held)
        keep = max(0.0, distance - radius) / distance if distance else 0.0
        point = [h + (t - h) * keep for h, t in zip(held, target)]
        edge_radius = max(radius, EDGE_SNAP_PIXELS)
        for axis, (low, size) in enumerate(((left, width), (top, height))):
            edge = low + size - 1
            if target[axis] <= low + edge_radius:
                point[axis] = low               # snap through edge tremor
            elif target[axis] >= edge - edge_radius:
                point[axis] = edge
        return tuple(point)

    def _reanchor(self, current, hand):
        """Resume after a dropout without moving the target."""
        current.state = "active"
        current.recovering = RECOVERY_FRAMES
        point = hand.point
        if current.kind == "move":
            panel = self.scene.panels.get(current.target_id)
            if panel:
                x, y = self._norm(point)
                current.offset = (panel.x - x, panel.y - y)
        elif current.kind == "resize":
            panel = self.scene.panels.get(current.target_id)
            if panel:
                current.start_point, current.start_object = point, replace(panel)
        elif current.kind in ("window_move", "window_resize"):
            rect = self.desktop.window_rect(current.target_id)
            if rect:
                current.start_point, current.start_object = point, rect
        elif current.kind == "scroll":
            current.start_point, current.scrolled = point, (0.0, 0.0)

    def _act(self, side, angle, now, dt):
        hand, settings = self._hands[side], self.settings
        current = self.interactions.get(side)
        if current:
            expected = settings.scroll_gesture if current.kind == "scroll" else "pinch"
            if hand.gesture == expected:
                if hand.other_frames and current.kind == "scroll":
                    self._reanchor(current, hand)   # ignore travel made out of pose
                hand.other_frames = current.recovering = 0
                self._continue(current, hand, angle, now, dt)
            elif current.recovering > 1 and hand.gesture == "unknown":
                current.recovering -= 1       # the pose is still being re-read
            elif current.recovering and current.kind == "pending":
                # It was let go out of sight: that is not a deliberate click.
                self._cancel(side, "released during tracking loss")
            else:
                hand.other_frames += 1
                if hand.other_frames >= settings.release_confirm_frames:
                    self._finish(side, now)
            return

        gesture = hand.gesture
        if gesture == "pinch":
            if hand.armed and hand.pose_frames >= settings.grab_confirm_frames \
                    and hand.fired != gesture:
                hand.fired = gesture
                self._begin_pinch(side, hand, angle, now, dt)
            return
        if self.desktop is None or not settings.windows_enabled:
            return
        if gesture in POINTER_POSES:
            # A hand that has only just appeared must hold the pose first.
            if (hand.pose_frames >= settings.grab_confirm_frames
                    and self._pointer_owner in (None, side) and not self._mouse_user()):
                self._pointer_owner = side
                self._move_cursor(hand.point)
            return
        if self._pointer_owner == side:
            self._pointer_owner = None
        if not hand.armed:
            return
        if gesture == "fist":
            if hand.fired != gesture and now - hand.pose_since >= FIST_MINIMIZE_SECONDS:
                window = self.desktop.foreground()
                hand.fired = gesture
                if window:
                    self.desktop.minimize(window)
                    self.message = "Window minimized"
            return
        if gesture == settings.right_click_gesture:
            if hand.fired != gesture and now - hand.pose_since >= settings.right_click_seconds:
                hand.fired = gesture
                self._right_click(side, hand)
        elif gesture == settings.scroll_gesture:
            if (hand.pose_frames >= settings.grab_confirm_frames
                    and now - hand.pose_since >= SCROLL_HOLD_SECONDS
                    and now - hand.pinch_at >= PINCH_SCROLL_LOCKOUT):
                self._begin_scroll(side, hand, now)

    def _owned(self, target_id):
        return any(item.target_id == target_id for item in self.interactions.values())

    def _mouse_user(self, besides=None):
        return next((i.hand for i in self.interactions.values()
                     if i.hand != besides and i.kind in ("pending", "drag", "hold")), None)

    def _panel_at(self, point):
        if not self.settings.nexus_enabled:
            return None
        return self.scene.hit_test(*self._norm(point))

    def _begin_pinch(self, side, hand, angle, now, dt):
        point = hand.point
        hit = self._panel_at(point)
        if hit:
            panel_id, mode = hit
            if self._owned(panel_id):
                self.message = f"{panel_id} is held by the other hand"
                return
            self.scene.raise_panel(panel_id)
            panel = self.scene.panels[panel_id]
            x, y = self._norm(point)
            current = Interaction(side, panel_id, "panel", mode, point, replace(panel), now,
                                  offset=(panel.x - x, panel.y - y))
            if mode == "move":
                current.rotation = RotationTracker(
                    smoothing=self.settings.rotation_smoothing,
                    deadzone=math.radians(self.settings.rotation_deadzone_degrees))
                current.rotation.update(angle, dt)
        else:
            if self.desktop is None or not self.settings.windows_enabled:
                return
            target = self.desktop.target_at(point)
            if target is None:
                self.message = "No target under the hand"
                return
            if target.kind == "window" and self._owned(target.hwnd):
                self.message = "That window is held by the other hand"
                return
            if target.zone == "resize":
                kind = "window_resize"
            else:
                kind = "pending"
                busy = self._mouse_user(besides=side)
                # A title bar can still be dragged through the window API.
                if busy and target.zone != "caption":
                    self.message = f"The mouse pointer is in use by the {busy.lower()} hand"
                    return
                if not busy:
                    self._pointer_owner = side
                    self._move_cursor(point)
            current = Interaction(side, target.hwnd, target.kind, kind, point, target.rect, now,
                                  zone=target.zone)
            if kind == "window_resize" or target.zone == "caption":
                self.desktop.focus(target.hwnd)
        hand.other_frames = 0
        self.interactions[side] = current
        self.last_event = ("grabbed", side, current.target_id)

    def _continue(self, current, hand, angle, now, dt):
        point, settings = hand.point, self.settings
        if current.target_type == "panel":
            panel = self.scene.panels.get(current.target_id)
            if panel is None or not panel.visible or not settings.nexus_enabled:
                self._cancel(current.hand, "panel is gone")
                return
            x, y = self._norm(point)
            if current.kind == "resize":
                sx, sy = self._norm(current.start_point)
                self.scene.resize(panel, current.start_object, x - sx, y - sy)
                return
            turn = current.rotation.update(angle, dt) * settings.rotation_sensitivity
            start = current.start_object.rotation
            panel.rotation = math.atan2(math.sin(start + turn), math.cos(start + turn))
            panel.x, panel.y = x + current.offset[0], y + current.offset[1]
            self.scene.clamp(panel)
            return

        if current.kind != "scroll" and current.target_type == "window" \
                and not self.desktop.is_window(current.target_id):
            self._cancel(current.hand, "window closed")
            return
        dx, dy = point[0] - current.start_point[0], point[1] - current.start_point[1]
        if current.kind == "pending":
            threshold = settings.drag_threshold * self._geometry()[0][3]
            if math.hypot(dx, dy) > threshold:
                if current.zone == "caption":
                    self._start_window_move(current, point)
                    self._continue(current, hand, angle, now, dt)
                else:
                    if self._press(current, now):
                        current.kind = "drag"
                        self._move_cursor(point)
            elif current.zone != "caption" and now - current.started >= settings.hold_seconds:
                if self._press(current, now):
                    current.kind = "hold"
        elif current.kind in ("drag", "hold"):
            if current.kind == "hold" and math.hypot(dx, dy) > NEAR_PIXELS / 4:
                current.kind = "drag"
            if current.kind == "drag":
                self._move_cursor(point)
        elif current.kind == "window_move":
            left, top, width, height = current.start_object
            self.desktop.place(current.target_id, round(left + dx), round(top + dy), width, height)
        elif current.kind == "window_resize":
            left, top, width, height = current.start_object
            self.desktop.place(current.target_id, left, top,
                               max(MIN_WINDOW[0], round(width + dx)),
                               max(MIN_WINDOW[1], round(height + dy)))
        elif current.kind == "scroll":
            self._scroll(current, dx, dy)

    def _start_window_move(self, current, point):
        if self.desktop.is_maximized(current.target_id):
            self.desktop.restore(current.target_id)
            rect = self.desktop.window_rect(current.target_id)
            if rect:  # put the restored title bar under the hand
                current.start_point = point
                current.start_object = (round(point[0] - rect[2] / 2), round(point[1] - 15),
                                        rect[2], rect[3])
        current.kind = "window_move"

    def _press(self, current, now):
        self._move_cursor(current.start_point, force=True)
        if not self._allowed(current.start_point, now):
            del self.interactions[current.hand]
            self._pointer_owner = None
            return False
        self._button(True)
        return True

    def _allowed(self, point, now):
        """A sensitive control needs a second, separate pinch."""
        if not self.settings.confirm_sensitive_clicks:
            return True
        started = self._clock()
        label = self.desktop.sensitive_label(point)
        if self._clock() - started > 0.1:
            self._last_frame = None      # a slow lookup is not a camera stall
        if not label:
            return True
        if (self._confirm and self._confirm[2] == label
                and now - self._confirm[0] <= CONFIRM_SECONDS
                and math.dist(point, self._confirm[1]) <= NEAR_PIXELS):
            self._confirm = None
            return True
        self._confirm = (now, point, label)
        self.message = f"'{label}' is sensitive - pinch it again to confirm"
        return False

    def _move_cursor(self, point, *, force=False):
        """Move the pointer. ``force`` is for button input: the physical mouse
        may have moved it since the last hand movement."""
        target = (round(point[0]), round(point[1]))
        if force or target != self._last_cursor:
            self._last_cursor = target
            self.desktop.move_cursor(*target)

    def _finish(self, side, now):
        current = self.interactions.pop(side)
        hand = self._hands.get(side)
        if hand:
            hand.fired = None          # the release has been confirmed
            if hand.gesture in ("fist", self.settings.right_click_gesture):
                # One movement, one action: relax the hand before the next one.
                hand.armed, hand.locked = False, hand.gesture
        if current.kind in ("drag", "hold"):
            self._button(False)
        elif current.kind == "pending":
            self._click(side, current, now)
        if current.kind != "scroll":
            self._last_release = now
        self.last_event = ("released", side, current.target_id)

    def _cancel(self, side, reason):
        current = self.interactions.pop(side, None)
        if current is None:
            return
        if self._pointer_owner == side:
            self._pointer_owner = None
        if current.kind in ("drag", "hold"):
            steps = [lambda: self.desktop.keys("escape"), lambda: self._button(False)]
            if current.kind == "hold":
                # Releasing over the pressed control would click it: move off first.
                steps.insert(0, lambda: self._move_cursor(self._away_from(current.start_point)))
            for step in steps:
                try:
                    step()
                except Exception as error:   # retried by _release_stuck_button
                    reason = f"{reason} ({error})"
        self.message = f"{side} hand cancelled: {reason}"
        self.last_event = ("released", side, current.target_id)

    def _away_from(self, point):
        left, top, width, height = self._geometry()[0]
        x = left + (width - 2 if point[0] - left < width / 2 else 1)
        y = top + (height // 3 if point[1] - top > height / 2 else 2 * height // 3)
        return x, y

    def _click(self, side, current, now):
        point = current.start_point
        busy = self._mouse_user(besides=side)
        if busy:
            self.message = f"The mouse pointer is in use by the {busy.lower()} hand"
            return
        if (self._last_click and now - self._last_click[0] <= DOUBLE_CLICK_SECONDS
                and math.dist(point, self._last_click[1]) <= NEAR_PIXELS):
            point = self._last_click[1]   # same pixel, so Windows sees a double-click
        self._move_cursor(point, force=True)
        if not self._allowed(point, now):
            return
        self._button(True)
        self._button(False)
        self._last_click = (now, point)
        self.message = "Click"

    def _right_click(self, side, hand):
        if self._mouse_user() or self._pointer_owner not in (None, side) \
                or self._panel_at(hand.point):
            return
        self._move_cursor(hand.point, force=True)
        self.desktop.right_click()
        self.message = "Right click"

    def _begin_scroll(self, side, hand, now):
        # Count travel made while the pose was being confirmed, except just
        # after a pinch, when the hand is often still settling.
        settled = hand.pose_since - hand.pinch_at >= PINCH_SCROLL_LOCKOUT
        start = hand.pose_point if settled else hand.point
        if self._panel_at(start):
            return
        target = self.desktop.target_at(start)
        if target is None:
            return
        self.interactions[side] = Interaction(side, ("scroll", target.hwnd), target.kind,
                                              "scroll", start, None, now)
        hand.other_frames = 0

    def _scroll(self, current, dx, dy):
        step = SCROLL_STEP_FACTOR * self._geometry()[0][3] / self.settings.scroll_sensitivity
        travel, done = (dx, dy), current.scrolled
        if current.scroll_axis is None:
            if max(abs(dx), abs(dy)) < step:
                return
            current.scroll_axis = "x" if abs(dx) > abs(dy) else "y"
        axis = 0 if current.scroll_axis == "x" else 1
        along, across = travel[axis] - done[axis], travel[1 - axis] - done[1 - axis]
        if abs(across) >= 3 * step and abs(across) > 2 * abs(along):
            # A clear turn to the other direction: start counting from here.
            current.scroll_axis = "y" if axis == 0 else "x"
            current.scrolled = travel
            return
        notches = int(along / step)
        if not notches:
            return
        anchor = list(travel)
        if abs(notches) <= MAX_NOTCHES:
            anchor[axis] = done[axis] + notches * step
        else:
            notches = max(-MAX_NOTCHES, min(MAX_NOTCHES, notches))
        current.scrolled = tuple(anchor)
        # Wheel sign: positive is up / right. Natural scrolling drags the content.
        if current.scroll_axis == "y":
            amount = notches if self.settings.scroll_natural else -notches
        else:
            amount = -notches if self.settings.scroll_natural else notches
        move = not self._mouse_user() and self._pointer_owner in (None, current.hand)
        if move:
            self._move_cursor(current.start_point, force=True)
        self.desktop.wheel(amount, horizontal=current.scroll_axis == "x",
                           hwnd=current.target_id[1], point=current.start_point,
                           use_cursor=move)

    def _swipes(self, events, now):
        if (not events or self.desktop is None or not self.settings.windows_enabled
                or not self.settings.window_swipes or self.interactions
                or now - self._last_release < 1.0
                # Swipes are global window commands. Require one clearly
                # isolated open-palm hand; another hand moving normally must
                # never authorize an Alt+Tab / window-management action.
                or len(self._hands) != 1
                or next(iter(self._hands.values())).gesture != "open_palm"):
            return
        event = events[-1]
        if self._last_swipe and self._last_swipe[1] == event \
                and now - self._last_swipe[0] < SWIPE_REPEAT_SECONDS:
            return
        self._last_swipe = (now, event)
        window = self.desktop.foreground()
        if event == "swipe_right":
            self.desktop.keys("alt", "tab")
        elif event == "swipe_left":
            self.desktop.keys("alt", "shift", "tab")
        elif event == "swipe_up" and window:
            self.desktop.maximize(window)
        elif event == "swipe_down" and window:
            if self.desktop.is_maximized(window):
                self.desktop.restore(window)
            else:
                self.desktop.minimize(window)
        self.message = event.replace("_", " ")

    def _build_state(self, active):
        hands, held_by, modes = {}, {}, {}
        for side, hand in self._hands.items():
            if hand.point is None:
                continue
            x, y = self._norm(hand.point)
            current = self.interactions.get(side)
            hands[side] = {
                "x": x, "y": y, "gesture": hand.gesture, "lost": hand.lost_frames > 0,
                "action": current.kind if current else
                          ("cursor" if self._pointer_owner == side else "idle"),
                "target_type": current.target_type if current else "",
                "target": str(current.target_id) if current else "",
            }
        for side, current in self.interactions.items():
            if current.target_type == "panel":
                held_by[side], modes[side] = current.target_id, current.kind
        return {
            "panels": self.scene.snapshot() if self.settings.nexus_enabled else (),
            "hands": hands, "held_by": held_by, "held_modes": modes,
            "active": active, "message": self.message, "last_event": self.last_event,
        }
