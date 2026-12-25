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

from .filters import OneEuroFilter, RotationTracker
from .settings import HandSettings
from .spatial import PanelScene

SIDES = ("Right", "Left")
POINTER_POSES = ("two_finger_cursor", "point")
STALL_SECONDS = 0.5          # no camera frames for this long cancels everything
JUMP_LIMIT = 0.2             # camera-space jump that means "not the same hand"
DOUBLE_CLICK_SECONDS = 0.6
CONFIRM_SECONDS = 4.0
NEAR_PIXELS = 40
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
    scroll_axis: str | None = None
    scrolled: tuple = (0.0, 0.0)


class _Hand:
    def __init__(self, settings):
        smoothing = settings.movement_smoothing
        cutoff, beta = 12.0 - 11.0 * smoothing, 8.0
        self.fx, self.fy = OneEuroFilter(cutoff, beta), OneEuroFilter(cutoff, beta)
        self.raw = None
        self.point = None
        self.gesture = "unknown"
        self.pose_since = 0.0
        self.pose_frames = 0
        self.other_frames = 0
        self.lost_frames = 0
        self.armed = True
        self.fired = False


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
        self._rearm = set()          # hands that must drop their pose first
        self._last_cursor = None
        self._last_click = None      # (time, point)
        self._confirm = None         # (time, point, label)
        self._last_release = -10.0
        self._last_time = None
        self._last_frame = None
        self._active = False
        self._seen_snapshot = False

    def apply_settings(self, settings):
        with self._lock:
            self.cancel_all("settings changed")
            self.settings = settings.validated()
            self._rearm.update(self._hands)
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
        angles = dict(snapshot.hand_angles)

        for side in tuple(self._hands):
            if side not in positions:
                self._lose(side)
        for side in SIDES:
            if side in positions:
                self._see(side, positions[side], gestures.get(side, "unknown"), now, dt)

        if not self._active:
            self.cancel_all("hand control inactive")
            return
        for side in SIDES:
            if side in positions:
                self._act(side, angles.get(side), now, dt)
        self._swipes(snapshot.motion_events, now)

    def _lose(self, side):
        hand = self._hands[side]
        hand.lost_frames += 1
        current = self.interactions.get(side)
        if current:
            current.state = "paused"
        if self._pointer_owner == side and not current:
            self._pointer_owner = None
        if hand.lost_frames > self.settings.tracking_grace_frames:
            if current:
                self._cancel(side, "tracking lost")
                self._rearm.add(side)
            if self._pointer_owner == side:
                self._pointer_owner = None
            del self._hands[side]

    def _see(self, side, raw, gesture, now, dt):
        hand = self._hands.get(side)
        if hand is None:
            hand = self._hands[side] = _Hand(self.settings)
            hand.armed = side not in self._rearm
            self._rearm.discard(side)
        jumped = hand.raw is not None and math.dist(raw, hand.raw) > JUMP_LIMIT
        returned = hand.lost_frames > 0
        if jumped:
            self._cancel(side, "hand position jumped")
            hand.armed = False
        if jumped or returned:
            hand.fx.reset()
            hand.fy.reset()
        x, y = raw
        if self.settings.movement_smoothing > 0:
            x, y = hand.fx(x, dt), hand.fy(y, dt)
        point = self.map_to_desktop(min(1.0, max(0.0, x)), min(1.0, max(0.0, y)))
        previous = hand.point
        dead = self.settings.movement_deadzone * self._geometry()[1][3]
        if hand.point is None or jumped or returned or math.dist(point, hand.point) >= dead:
            hand.point = point
        current = self.interactions.get(side)
        if current and current.state == "paused":
            moved = previous is None or math.dist(point, previous) > NEAR_PIXELS * 2
            if current.kind in ("drag", "hold") and moved:
                # A mouse drag cannot be re-based, so do not jump it.
                self._cancel(side, "tracking lost during drag")
                hand.armed = False
            else:
                self._reanchor(current, hand)
        hand.raw, hand.lost_frames = raw, 0
        if gesture != hand.gesture:
            hand.gesture, hand.pose_since, hand.pose_frames, hand.fired = gesture, now, 0, False
        hand.pose_frames += 1
        if gesture != "pinch" and gesture != self.settings.scroll_gesture \
                and gesture != self.settings.right_click_gesture:
            hand.armed = True

    def _reanchor(self, current, hand):
        """Resume after a dropout without moving the target."""
        current.state = "active"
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
                hand.other_frames = 0
                self._continue(current, hand, angle, now, dt)
            else:
                hand.other_frames += 1
                if hand.other_frames >= settings.release_confirm_frames:
                    self._finish(side, now)
            return

        gesture = hand.gesture
        if gesture == "pinch":
            if hand.armed and hand.pose_frames >= settings.grab_confirm_frames and not hand.fired:
                hand.fired = True
                self._begin_pinch(side, hand, angle, now, dt)
            return
        if self.desktop is None or not settings.windows_enabled:
            return
        if gesture in POINTER_POSES:
            if self._pointer_owner in (None, side) and not self._mouse_user():
                self._pointer_owner = side
                self._move_cursor(hand.point)
            return
        if self._pointer_owner == side:
            self._pointer_owner = None
        if not hand.armed:
            return
        if gesture == settings.right_click_gesture:
            if not hand.fired and now - hand.pose_since >= settings.right_click_seconds:
                hand.fired = True
                self._right_click(side, hand)
        elif gesture == settings.scroll_gesture and hand.pose_frames >= settings.grab_confirm_frames:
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
        self._move_cursor(current.start_point)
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

    def _move_cursor(self, point):
        target = (round(point[0]), round(point[1]))
        if target != self._last_cursor:
            self._last_cursor = target
            self.desktop.move_cursor(*target)

    def _finish(self, side, now):
        current = self.interactions.pop(side)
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
        self._move_cursor(point)
        if not self._allowed(point, now):
            return
        self._button(True)
        self._button(False)
        self._last_click = (now, point)
        self.message = "Click"

    def _right_click(self, side, hand):
        if self._mouse_user() or self._panel_at(hand.point):
            return
        self._move_cursor(hand.point)
        self.desktop.right_click()
        self.message = "Right click"

    def _begin_scroll(self, side, hand, now):
        if self._panel_at(hand.point):
            return
        target = self.desktop.target_at(hand.point)
        if target is None:
            return
        self.interactions[side] = Interaction(side, ("scroll", target.hwnd), target.kind,
                                              "scroll", hand.point, None, now)
        hand.other_frames = 0

    def _scroll(self, current, dx, dy):
        step = 0.03 * self._geometry()[0][3] / self.settings.scroll_sensitivity
        if current.scroll_axis is None:
            if max(abs(dx), abs(dy)) < step:
                return
            current.scroll_axis = "x" if abs(dx) > abs(dy) else "y"
        travel = dx if current.scroll_axis == "x" else dy
        done = current.scrolled[0]
        notches = int((travel - done) / step)
        if not notches:
            return
        current.scrolled = (done + notches * step, 0.0)
        # Wheel sign: positive is up / right. Natural scrolling drags the content.
        if current.scroll_axis == "y":
            amount = notches if self.settings.scroll_natural else -notches
        else:
            amount = -notches if self.settings.scroll_natural else notches
        move = not self._mouse_user()
        if move:
            self._move_cursor(current.start_point)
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
