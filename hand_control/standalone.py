"""Standalone console launcher for Windows hand-controlled desktop input.

This runs independently of the NEXUS assistant and UI. Camera inference stays
in the dedicated MediaPipe environment; this process owns guarded desktop input.
"""

from __future__ import annotations

import argparse
import os
import sys
import time

from .service import HandControlService


class _StandaloneDesktop:
    """Expose only pointer and scrolling operations to the hand controller."""

    def __init__(self):
        # Reuse the existing Windows UIA safety checks without starting the
        # NEXUS assistant, its UI, or its application lifecycle.
        from tools.desktop import DesktopControlTool
        self._desktop = DesktopControlTool()

    def move_pointer_normalized(self, x, y):
        return self._desktop.move_pointer_normalized(x, y)

    def click_pointer_normalized(self, x, y):
        return self._desktop.click_pointer_normalized(x, y)

    def perform_mouse_action(self, action, target=None, direction=None, amount=3):
        return self._desktop.perform_mouse_action(
            action, target=target, direction=direction, amount=amount
        )

    def execute(self, query):
        # THUMBS_UP confirms NEXUS-owned pending actions. A standalone session
        # has no such queue, so never route that gesture into the assistant.
        from tools.response import ToolResponse
        return ToolResponse.failure(
            "There is no pending confirmation in standalone desktop-control mode."
        )


def _read_quit_key() -> bool:
    """Return True when Q is pressed, without blocking the status loop."""
    if os.name == "nt":
        import msvcrt
        pressed = False
        while msvcrt.kbhit():
            key = msvcrt.getwch()
            if key.casefold() == "q":
                pressed = True
        return pressed

    import select
    readable, _, _ = select.select([sys.stdin], [], [], 0)
    return bool(readable and sys.stdin.read(1).casefold() == "q")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Control the Windows desktop with hand gestures."
    )
    parser.add_argument(
        "--preview", action="store_true",
        help="show the camera/landmark diagnostic preview window",
    )
    args = parser.parse_args(argv)

    if os.name != "nt":
        print("Standalone hand desktop control is supported on Windows only.")
        return 2

    try:
        controller = __import__(
            "hand_control.controller", fromlist=["HandControlController"]
        ).HandControlController(desktop=_StandaloneDesktop())
        service = HandControlService(
            controller=controller,
            debug_preview=args.preview,
        )
    except Exception as error:
        print(f"Could not initialise desktop control: {type(error).__name__}: {error}")
        return 1

    print("HAND-CONTROLLED DESKTOP")
    print("-----------------------")
    print("Starting camera and hand tracking...")
    print("Control is DISABLED until you deliberately hold a RIGHT-HAND PEACE sign for 2 seconds.")
    print("Press Q in this console or Ctrl+C to quit.")
    print()

    last_prompt = None
    exit_code = 0
    try:
        service.start()
        while service.is_running:
            snapshot = service.snapshot
            prompt = snapshot.activation.prompt
            if prompt != last_prompt:
                print(prompt)
                last_prompt = prompt
            if snapshot.error:
                print(f"Hand tracking stopped: {snapshot.error}")
                exit_code = 1
                break
            if _read_quit_key():
                break
            time.sleep(0.05)

        final_snapshot = service.snapshot
        if final_snapshot.error:
            print(f"Hand tracking error: {final_snapshot.error}")
            exit_code = 1
        elif not final_snapshot.running and service.last_error:
            print(f"Hand-control service error: {service.last_error}")
            exit_code = 1
    except KeyboardInterrupt:
        print("\nStopping hand control...")
    except Exception as error:
        print(f"Hand-control startup/runtime error: {type(error).__name__}: {error}")
        exit_code = 1
    finally:
        stopped = service.stop(timeout=5.0)
        if stopped:
            print("Hand control stopped. Camera and desktop-action threads released.")
        else:
            print("WARNING: Hand control did not stop cleanly.")
            exit_code = 1

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
