"""A fake Windows desktop and snapshot builder for dispatcher tests."""
from hand_control.activation import ActivationStatus
from hand_control.dispatcher import InteractionDispatcher
from hand_control.gesture_recognizer import Gesture, GestureDetection
from hand_control.protocol import HandWorkerSnapshot
from hand_control.settings import HandSettings
from hand_control.spatial import PanelScene, SpatialPanel
from hand_control.windows_backend import Target

# No smoothing and a 1:1 camera mapping, so expected positions are exact.
PLAIN = dict(movement_smoothing=0.0, movement_deadzone=0.0, rotation_smoothing=0.0,
             rotation_deadzone_degrees=0.0, grab_confirm_frames=1,
             release_confirm_frames=1, left=0.0, right=1.0, top=0.0, bottom=1.0)


class FakeDesktop:
    def __init__(self):
        self.log = []
        # hwnd -> rectangle; later entries are on top
        self.windows = {1: (0, 0, 400, 1000), 2: (1200, 0, 400, 1000)}
        self.zones = {}
        self.maximized = set()
        self.sensitive = None
        self.active_window = 1
        self.fail = False

    def screens(self):
        return (0, 0, 1600, 1000), (0, 0, 1600, 1000)

    def target_at(self, point):
        x, y = point
        for hwnd, (left, top, w, h) in reversed(list(self.windows.items())):
            if left <= x < left + w and top <= y < top + h:
                zone = self.zones.get(hwnd, "client")
                return Target(hwnd, "window", zone, (left, top, w, h))
        return Target(99, "desktop", "client", (0, 0, 1600, 1000))

    def window_rect(self, hwnd):
        return self.windows.get(hwnd)

    def is_window(self, hwnd):
        return hwnd in self.windows or hwnd == 99

    def is_maximized(self, hwnd):
        return hwnd in self.maximized

    def place(self, hwnd, x, y, w, h):
        if self.fail:
            raise OSError("refused")
        self.windows[hwnd] = (x, y, w, h)
        self.log.append(("place", hwnd, x, y, w, h))

    def foreground(self):
        return self.active_window

    def sensitive_label(self, point):
        return self.sensitive

    def emergency_keys_down(self):
        return False

    def __getattr__(self, name):
        if name in {"move_cursor", "button", "right_click", "keys", "wheel", "focus",
                    "maximize", "minimize", "restore"}:
            return lambda *args, **kwargs: self.log.append((name, *args))
        raise AttributeError(name)

    def calls(self, name):
        return [item for item in self.log if item[0] == name]


def snap(*hands, active=True, angles=None, events=(), running=True, error=None):
    """Each hand is (side, gesture, x, y) with x, y as screen fractions."""
    return HandWorkerSnapshot(
        detections=tuple(GestureDetection(Gesture(g), s, 0.9, {}) for s, g, _, _ in hands),
        activation=ActivationStatus(active, "", 0.0), fps=30.0,
        hands_detected=len(hands), running=running, error=error,
        hand_positions=tuple((s, x, y, 0.0) for s, _, x, y in hands),
        hand_angles=tuple((angles or {}).items()), motion_events=tuple(events))


class Rig:
    def __init__(self, panels=None, windows=True, **settings):
        self.desktop = FakeDesktop() if windows else None
        scene = PanelScene(panels if panels is not None else
                           [SpatialPanel("p1", 0.5, 0.3, 0.2, 0.2)], aspect=1.6)
        self.d = InteractionDispatcher(scene, self.desktop,
                                       HandSettings(**{**PLAIN, **settings}))
        self.now = 0.0

    def feed(self, *hands, times=1, dt=1 / 30, **kwargs):
        for _ in range(times):
            self.now += dt
            state = self.d.update(snap(*hands, **kwargs), now=self.now)
        return state

    def panel(self, name="p1"):
        return self.d.scene.panels[name]
