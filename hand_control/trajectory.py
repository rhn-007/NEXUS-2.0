"""Movement-gesture encoding inspired by Jarvis's grid-based recognizer.

NEXUS uses normalized MediaPipe fingertip coordinates instead of colour
contours. The encoder reduces a drawn path to a compact 8-direction sequence.
"""

from __future__ import annotations

import math


class TrajectoryEncoder:
    DIRECTIONS = ("E", "SE", "S", "SW", "W", "NW", "N", "NE")

    def __init__(
        self,
        *,
        grid_size: int = 6,
        minimum_path_length: float = 0.055,
        minimum_step: float = 0.012,
    ):
        if grid_size < 3:
            raise ValueError("grid_size must be at least 3.")
        if not 0.0 < minimum_path_length <= 1.0:
            raise ValueError("minimum_path_length must be in (0, 1].")
        if not 0.0 < minimum_step <= 1.0:
            raise ValueError("minimum_step must be in (0, 1].")
        self.grid_size = int(grid_size)
        self.minimum_path_length = float(minimum_path_length)
        self.minimum_step = float(minimum_step)

    def encode(self, points) -> str:
        """Return a direction sequence, or an empty string for a tiny/noisy path."""
        clean = []
        for point in points or ():
            if len(point) != 2:
                continue
            try:
                x, y = float(point[0]), float(point[1])
            except (TypeError, ValueError):
                continue
            if not (math.isfinite(x) and math.isfinite(y)):
                continue
            if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
                continue
            if not clean or math.dist(clean[-1], (x, y)) >= self.minimum_step:
                clean.append((x, y))

        if len(clean) < 3:
            return ""

        min_x = min(point[0] for point in clean)
        max_x = max(point[0] for point in clean)
        min_y = min(point[1] for point in clean)
        max_y = max(point[1] for point in clean)
        scale = max(max_x - min_x, max_y - min_y)
        if scale < self.minimum_path_length:
            return ""

        # Preserve the path's aspect ratio while fitting it into a square grid.
        offset_x = (scale - (max_x - min_x)) / 2.0
        offset_y = (scale - (max_y - min_y)) / 2.0
        cells = []
        for x, y in clean:
            gx = (x - min_x + offset_x) / scale * (self.grid_size - 1)
            gy = (y - min_y + offset_y) / scale * (self.grid_size - 1)
            cell = (
                min(self.grid_size - 1, max(0, int(round(gx)))),
                min(self.grid_size - 1, max(0, int(round(gy)))),
            )
            if not cells or cell != cells[-1]:
                cells.append(cell)

        sequence = []
        for first, second in zip(cells, cells[1:]):
            dx = second[0] - first[0]
            dy = second[1] - first[1]
            if dx == 0 and dy == 0:
                continue
            angle = math.atan2(dy, dx)
            index = int(round(angle / (math.pi / 4.0))) % 8
            direction = self.DIRECTIONS[index]
            if not sequence or sequence[-1] != direction:
                sequence.append(direction)

        return "-".join(sequence)


def sequence_similarity(first: str, second: str) -> float:
    """Normalized Levenshtein similarity for two encoded movement sequences."""
    left = [item for item in str(first).split("-") if item]
    right = [item for item in str(second).split("-") if item]
    if not left and not right:
        return 1.0
    if not left or not right:
        return 0.0

    previous = list(range(len(right) + 1))
    for row, token in enumerate(left, start=1):
        current = [row]
        for column, other in enumerate(right, start=1):
            current.append(min(
                current[-1] + 1,
                previous[column] + 1,
                previous[column - 1] + (token != other),
            ))
        previous = current
    distance = previous[-1]
    return max(0.0, 1.0 - distance / max(len(left), len(right)))
