"""The NEXUS entity: a GPU-rendered golden holographic intelligence.

    from desktop.entity import EntityView, controller
    view = EntityView(parent, quality="balanced")      # place it on a screen
    get_controller().set_state("thinking")                 # or call view.set_state(...)

See controller.py (shared simulation), renderer.py / shaders.py (OpenGL) and
view.py (widget with automatic CPU fallback).
"""

from desktop.entity.controller import VALID_STATES, shared as get_controller  # noqa: F401
from desktop.entity.view import EntityView, gl_available  # noqa: F401
from desktop.entity.widget import surface_format  # noqa: F401
