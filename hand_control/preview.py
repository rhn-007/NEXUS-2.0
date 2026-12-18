"""Standalone webcam preview for validating NEXUS live gesture recognition.

Run from the repository root with:
    D:\\NEXUS_MODELS\\hand_control\\venv\\Scripts\\python.exe -m hand_control.preview

Press Q or Escape to exit. This preview does not execute desktop actions.
"""

import time

import cv2

from . import config
from .activation import GestureActivation
from .gesture_recognizer import GestureRecognizer, Gesture
from .runtime import GestureStabilizer, recognize_result
from .tracker import HandTracker


CONNECTIONS = (
    (0, 1), (1, 2), (2, 3), (3, 4),
    (0, 5), (5, 6), (6, 7), (7, 8),
    (5, 9), (9, 10), (10, 11), (11, 12),
    (9, 13), (13, 14), (14, 15), (15, 16),
    (13, 17), (17, 18), (18, 19), (19, 20),
    (0, 17),
)

COLORS = {
    "Left": (255, 180, 50),
    "Right": (50, 220, 100),
}


def draw_hands(frame, recognized_hands):
    """Draw hand skeletons and stabilized gesture labels."""
    height, width = frame.shape[:2]

    for hand, detection in recognized_hands:
        side = detection.handedness
        color = COLORS.get(side, (235, 235, 235))
        points = [
            (int(point.x * width), int(point.y * height))
            for point in hand.points
        ]

        for start, end in CONNECTIONS:
            cv2.line(frame, points[start], points[end], color, 2, cv2.LINE_AA)
        for point in points:
            cv2.circle(frame, point, 4, color, -1, cv2.LINE_AA)

        wrist_x, wrist_y = points[0]
        gesture_name = (
            detection.gesture.value.replace("_", " ").upper()
            if detection.gesture is not Gesture.UNKNOWN
            else "HOLD POSE..."
        )
        label = f"{side}: {gesture_name}  {detection.confidence:.2f}"
        cv2.putText(
            frame, label, (wrist_x, max(24, wrist_y - 14)),
            cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 2, cv2.LINE_AA,
        )

    return frame


def open_camera():
    """Open the configured camera, trying DirectShow before default backend."""
    camera = cv2.VideoCapture(config.CAMERA_INDEX, cv2.CAP_DSHOW)
    if not camera.isOpened():
        camera.release()
        camera = cv2.VideoCapture(config.CAMERA_INDEX)

    if not camera.isOpened():
        camera.release()
        raise RuntimeError(
            f"Unable to open camera index {config.CAMERA_INDEX}."
        )

    camera.set(cv2.CAP_PROP_FRAME_WIDTH, config.FRAME_WIDTH)
    camera.set(cv2.CAP_PROP_FRAME_HEIGHT, config.FRAME_HEIGHT)
    return camera


def main():
    camera = None
    tracker = None
    fps = 0.0
    previous_time = time.perf_counter()
    recognizer = GestureRecognizer()
    stabilizer = GestureStabilizer(required_frames=4)
    activation = GestureActivation()

    try:
        print("Opening NEXUS hand-recognition camera...")
        camera = open_camera()
        tracker = HandTracker()

        print("Live gesture recognition ready. Hold a pose briefly.")
        print("Right-hand PEACE for 2 seconds: activate hand-control mode.")
        print("Right-hand FIST for 2 seconds: deactivate hand-control mode.")
        print("Losing the right hand for 1.5 seconds also deactivates it.")
        print("Preview only: desktop actions are not connected.")
        print("Press Q or Escape to exit.")

        while True:
            success, frame = camera.read()
            if not success or frame is None:
                print("Camera frame could not be read; stopping preview.")
                break

            result = tracker.detect(frame)
            raw_pairs = recognize_result(result, recognizer)
            stable_detections = stabilizer.update(
                [detection for _, detection in raw_pairs]
            )
            visible_pairs = [
                (hand, detection)
                for (hand, _), detection in zip(raw_pairs, stable_detections)
            ]
            status = activation.update(stable_detections)
            draw_hands(frame, visible_pairs)

            now = time.perf_counter()
            elapsed = now - previous_time
            previous_time = now
            if elapsed > 0:
                instantaneous_fps = 1.0 / elapsed
                fps = (
                    instantaneous_fps if fps == 0.0
                    else 0.9 * fps + 0.1 * instantaneous_fps
                )

            state_color = (50, 220, 100) if status.active else (0, 170, 255)
            cv2.putText(
                frame, f"FPS: {fps:.1f}", (15, 30),
                cv2.FONT_HERSHEY_SIMPLEX, 0.7, (245, 245, 245), 2, cv2.LINE_AA,
            )
            cv2.putText(
                frame,
                f"Hands detected: {len(raw_pairs)}/{config.MAX_HANDS}",
                (15, 60), cv2.FONT_HERSHEY_SIMPLEX, 0.7,
                (245, 245, 245), 2, cv2.LINE_AA,
            )
            cv2.putText(
                frame, status.prompt, (15, 95),
                cv2.FONT_HERSHEY_SIMPLEX, 0.55, state_color, 2, cv2.LINE_AA,
            )
            if status.hold_progress > 0:
                bar_width = int(220 * status.hold_progress)
                cv2.rectangle(frame, (15, 108), (235, 118), (65, 65, 65), 1)
                cv2.rectangle(frame, (16, 109), (16 + bar_width, 117),
                              state_color, -1)

            cv2.putText(
                frame, "PREVIEW ONLY - NO DESKTOP ACTIONS", (15, 145),
                cv2.FONT_HERSHEY_SIMPLEX, 0.52, (0, 190, 255), 2, cv2.LINE_AA,
            )

            cv2.imshow(config.WINDOW_NAME, frame)
            key = cv2.waitKey(1) & 0xFF
            if key in (ord("q"), 27):
                break

    finally:
        activation.reset()
        stabilizer.reset()
        if tracker is not None:
            tracker.close()
        if camera is not None:
            camera.release()
        cv2.destroyAllWindows()
        print("Hand recognition stopped; activation disabled and camera released.")


if __name__ == "__main__":
    main()
