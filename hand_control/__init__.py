"""NEXUS hand-control subsystem.

The tracking engine is intentionally isolated from the main NEXUS runtime.
"""

from .gesture_library import GestureLibrary
from .trajectory import TrajectoryEncoder

__all__ = ["GestureLibrary", "TrajectoryEncoder"]
