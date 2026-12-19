"""Run real NEXUS hand control with a visible camera/debug window.

Run from the repository root with the main NEXUS venv:
    venv\\Scripts\\python.exe -m hand_control.live_debug

The camera and preview run in the dedicated hand venv. Desktop actions run
through the main venv's guarded DesktopControlTool. Press Q/Escape in the
preview or Ctrl+C in this console to stop everything.
"""

from __future__ import annotations

import time

from .service import HandControlService


def main():
    service = HandControlService(debug_preview=True)
    try:
        print("Starting NEXUS LIVE HAND DEBUG...")
        print("Camera preview and real mouse control will run together.")
        print("Hold right-hand PEACE for 2 seconds to activate.")
        print("Use TWO_FINGER_CURSOR to move; PINCH to click once.")
        print("Press Q/Escape in the camera window or Ctrl+C here to stop.")
        service.start()
        last_report = None
        while service.is_running:
            snapshot = service.snapshot
            controller = service.controller
            gestures = ", ".join(
                f"{item.handedness}:{item.gesture.value}({item.confidence:.2f})"
                for item in snapshot.detections
            ) or "none"
            report = (
                snapshot.activation.active,
                gestures,
                controller.last_action,
                controller.last_error,
                snapshot.error,
            )
            if report != last_report:
                print(
                    f"ACTIVE={report[0]} | GESTURES={report[1]} | "
                    f"LAST ACTION={report[2] or '-'} | "
                    f"CLICK/ACTION ERROR={report[3] or '-'} | "
                    f"WORKER ERROR={report[4] or '-'}"
                )
                last_report = report
            time.sleep(0.05)
    except KeyboardInterrupt:
        print("\nStopping live debug...")
    except Exception as error:
        print(f"Live debug could not start: {type(error).__name__}: {error}")
        return 1
    finally:
        if service.is_running:
            service.stop(timeout=5.0)
        else:
            service.controller.stop(timeout=2.0)
        print("NEXUS live hand debug stopped; controller disabled.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
