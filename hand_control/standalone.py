"""Standalone NEXUS spatial-control launcher.

Runs camera inference in the dedicated MediaPipe environment and maps hand
poses to virtual-panel state only. It deliberately sends no mouse or keyboard
input to Windows.
"""
from __future__ import annotations

import argparse
import os

from .service import HandControlService
from .spatial import SpatialInteractionEngine


class _SpatialOnlyController:
    """Controller adapter: spatial updates only, no desktop-input methods."""

    def __init__(self):
        self._engine_options = {
            "mirror_x": False,
            "grab_confirm_frames": 1,
            "release_confirm_frames": 1,
            "smoothing": 0.35,
            "input_smoothing": 0.28,
            "rotation_smoothing": 0.20,
            "movement_deadzone": 0.004,
        }
        self.engine = SpatialInteractionEngine(**self._engine_options)
        self.last_state = self.engine.state()

    def start(self):
        self.engine = SpatialInteractionEngine(**self._engine_options)
        self.last_state = self.engine.state()

    def update(self, snapshot):
        self.last_state = self.engine.update(snapshot)
        event = self.last_state.get("last_event")
        if event:
            action, side, panel_id = event
            print(f"SPATIAL: {side} hand {action} {panel_id}")

    def stop(self, timeout=2.0):
        self.engine.release_all()
        self.last_state = self.engine.state()
        return True


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Manipulate virtual NEXUS panels with hand gestures."
    )
    parser.add_argument(
        "--preview", action="store_true",
        help="show the camera/landmark diagnostic preview window",
    )
    args = parser.parse_args(argv)

    if os.name != "nt":
        print("Standalone NEXUS spatial control is supported on Windows only.")
        return 2

    spatial_controller = _SpatialOnlyController()
    try:
        service = HandControlService(
            controller=spatial_controller,
            debug_preview=args.preview,
        )
    except Exception as error:
        print(f"Could not initialise spatial control: {type(error).__name__}: {error}")
        return 1

    print("NEXUS SPATIAL CONTROL")
    print("---------------------")
    print("Virtual panels only. Windows mouse and keyboard input are disabled.")
    print("Hold RIGHT-HAND PEACE for 2 seconds to activate tracking.")
    print("PINCH a panel centre to move it; pinch its lower-right grip to resize.")
    print("MAKE A FIST over a panel and turn your wrist to rotate it; OPEN your hand to release.")
    print("Both hands can manipulate separate panels.")
    print("Press Q or ESC in the fullscreen workspace to exit.")
    exit_code = 0
    try:
        service.start()
        if service.is_running:
            from .spatial_view import run_spatial_workspace
            exit_code = run_spatial_workspace(spatial_controller)
        else:
            final_snapshot = service.snapshot
            if final_snapshot.error:
                print(f"Hand tracking error: {final_snapshot.error}")
                exit_code = 1
            elif service.last_error:
                print(f"Spatial-control service error: {service.last_error}")
                exit_code = 1
    except KeyboardInterrupt:
        print("\nStopping spatial control...")
    except Exception as error:
        print(f"Spatial-control startup/runtime error: {type(error).__name__}: {error}")
        exit_code = 1
    finally:
        stopped = service.stop(timeout=5.0)
        if stopped:
            print("Spatial control stopped. Camera and worker resources released.")
        else:
            print("WARNING: Spatial control did not stop cleanly.")
            exit_code = 1

    print("Final virtual-panel positions:")
    for panel in spatial_controller.last_state["panels"]:
        print(f"  {panel['id']}: x={panel['x']:.3f}, y={panel['y']:.3f}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
