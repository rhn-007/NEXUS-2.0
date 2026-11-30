"""The dark colours the interface is built on (no Qt, so it can be tested).

Qt's default (Fusion) palette is light. Any widget that has no background of
its own, or whose children are faded out, shows that light colour. Every
window and container in NEXUS therefore gets this dark palette, so nothing
can ever show white or grey, including while the start-up screen fades out.
"""

BACKGROUND = (4, 6, 9)        # the near-black the HUD backdrop is drawn on
SURFACE = (12, 14, 18)        # input fields, list backgrounds
TEXT = (240, 228, 208)
DISABLED_TEXT = (107, 98, 86)
AMBER_SELECTION = (150, 85, 20)

# QPalette role name -> colour. Every role that can be painted behind a widget.
DARK_ROLES = {
    "Window": BACKGROUND,
    "Base": SURFACE,
    "AlternateBase": BACKGROUND,
    "Button": SURFACE,
    "WindowText": TEXT,
    "Text": TEXT,
    "ButtonText": TEXT,
    "BrightText": (255, 232, 190),
    "ToolTipBase": (20, 16, 10),
    "ToolTipText": (255, 217, 160),
    "Highlight": AMBER_SELECTION,
    "HighlightedText": (255, 240, 215),
    "PlaceholderText": DISABLED_TEXT,
    "Light": (40, 32, 22),
    "Midlight": (24, 20, 14),
    "Mid": (18, 16, 12),
    "Dark": (2, 3, 5),
    "Shadow": (0, 0, 0),
}
