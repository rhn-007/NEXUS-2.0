import unittest

from hand_control.gesture_recognizer import Gesture, GestureDetection
from hand_control.landmarks import HandLandmarks, Point3D
from hand_control.two_hand_recognizer import TwoHandRecognizer


def make_hand(x, side):
    points = [Point3D(x, 0.5, 0.0) for _ in range(21)]
    for index, ox, oy in ((0, 0, 0), (5, -0.02, -0.01), (9, 0, -0.02),
                          (13, 0.02, -0.01), (17, 0.04, 0)):
        points[index] = Point3D(x + ox, 0.5 + oy, 0.0)
    return HandLandmarks(tuple(points), side, 1.0)


def open_detections():
    return (
        GestureDetection(Gesture.OPEN_PALM, "Left", 1.0, {}),
        GestureDetection(Gesture.OPEN_PALM, "Right", 1.0, {}),
    )


class TwoHandRecognizerTests(unittest.TestCase):
    def test_detects_hands_moving_apart(self):
        recognizer = TwoHandRecognizer()
        self.assertEqual(recognizer.update(
            [make_hand(.3, "Left"), make_hand(.7, "Right")],
            open_detections(), now=0.0), ())
        self.assertEqual(recognizer.update(
            [make_hand(.2, "Left"), make_hand(.8, "Right")],
            open_detections(), now=.3), ("zoom_in",))

    def test_detects_hands_moving_together(self):
        recognizer = TwoHandRecognizer()
        recognizer.update([make_hand(.2, "Left"), make_hand(.8, "Right")],
                          open_detections(), now=0.0)
        self.assertEqual(recognizer.update(
            [make_hand(.3, "Left"), make_hand(.7, "Right")],
            open_detections(), now=.3), ("zoom_out",))

    def test_open_palms_emit_once_after_hold(self):
        recognizer = TwoHandRecognizer(open_hold_seconds=.4)
        hands = [make_hand(.3, "Left"), make_hand(.7, "Right")]
        self.assertEqual(recognizer.update(hands, open_detections(), now=0.0), ())
        self.assertEqual(recognizer.update(hands, open_detections(), now=.5),
                         ("two_hands_open",))
        self.assertEqual(recognizer.update(hands, open_detections(), now=.7), ())

    def test_missing_hand_resets_state(self):
        recognizer = TwoHandRecognizer()
        recognizer.update([make_hand(.3, "Left"), make_hand(.7, "Right")],
                          open_detections(), now=0.0)
        self.assertEqual(recognizer.update([make_hand(.3, "Left")],
                                           open_detections(), now=.2), ())


if __name__ == "__main__":
    unittest.main()
