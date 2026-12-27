"""Colours, fonts and the global style sheet for the NEXUS desktop interface."""

from PySide6.QtGui import QColor, QFont, QPalette

from desktop.palette_data import BACKGROUND, DARK_ROLES

# Palette: near-black with amber / gold energy light. No blue or cyan.
AMBER = (255, 163, 58)
GOLD = (255, 205, 120)
HOT = (255, 232, 190)
DIM = (150, 118, 76)
TEXT = (240, 228, 208)
FAINT = (120, 104, 82)


def rgba(rgb, alpha=255):
    return QColor(rgb[0], rgb[1], rgb[2], alpha)


def make_font(px=13, bold=False, spacing=0.0, family="Segoe UI"):
    """Pixel-sized font with optional letter spacing (QSS cannot do spacing)."""
    font = QFont(family)
    font.setPixelSize(px)
    font.setBold(bold)
    if spacing:
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
    return font


def mono_font(px=12, bold=False, spacing=0.0):
    return make_font(px, bold, spacing, family="Consolas")


def apply_dark_palette(target):
    """
    Give an application or widget the dark palette. Called before any window
    is shown so the first paint is already dark (no white flash), and again on
    the main window so containers never fall back to Qt's light default.
    """

    palette = QPalette()
    for name, rgb in DARK_ROLES.items():
        palette.setColor(getattr(QPalette.ColorRole, name), rgba(rgb))

    disabled = QPalette.ColorGroup.Disabled
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text,
                 QPalette.ColorRole.ButtonText):
        palette.setColor(disabled, role, rgba((107, 98, 86)))

    target.setPalette(palette)


STYLE_SHEET = """
QMainWindow, QStackedWidget { background: #030405; }
QWidget { color: #F0E4D0; }
QLabel { background: transparent; }
QToolTip {
    background: #100D08; color: #FFE0B0;
    border: 1px solid rgba(255, 163, 58, 150);
    padding: 6px 8px;
}
QFrame { background: transparent; }

QLineEdit, QPlainTextEdit {
    background: rgba(7, 9, 12, 235);
    border: 1px solid rgba(255, 163, 58, 66);
    border-radius: 10px;
    padding: 10px 14px;
    color: #FFF0D8;
    selection-background-color: rgba(255, 150, 40, 145);
}
QLineEdit:focus, QPlainTextEdit:focus {
    border: 1px solid rgba(255, 190, 105, 210);
    background: rgba(12, 11, 10, 245);
}
QLineEdit:disabled { color: #756653; border-color: rgba(255, 255, 255, 24); }

QPushButton {
    background: rgba(255, 150, 50, 17);
    color: #FFD29A;
    border: 1px solid rgba(255, 174, 82, 95);
    border-radius: 9px;
    padding: 9px 15px;
}
QPushButton:hover {
    background: rgba(255, 150, 50, 42);
    border-color: rgba(255, 194, 115, 190);
    color: #FFF0D8;
}
QPushButton:pressed { background: rgba(255, 150, 50, 82); }
QPushButton:disabled {
    color: #6b6256;
    border-color: rgba(255, 255, 255, 24);
    background: rgba(255, 255, 255, 4);
}

QTextBrowser, QListWidget {
    background: transparent;
    border: none;
    color: #EADFCB;
    selection-background-color: rgba(255, 150, 40, 90);
}
QListWidget::item {
    padding: 11px 9px;
    margin: 2px 0;
    border-bottom: 1px solid rgba(255, 163, 58, 25);
    border-radius: 5px;
}
QListWidget::item:selected {
    background: rgba(255, 150, 40, 38);
    color: #FFE0B0;
    border-left: 2px solid #FFB65D;
}
QListWidget::item:hover { background: rgba(255, 150, 40, 17); }

QComboBox {
    background: rgba(7, 9, 12, 230);
    border: 1px solid rgba(255, 163, 58, 75);
    border-radius: 9px;
    padding: 9px 13px;
    color: #FFD9A0;
    min-width: 190px;
}
QComboBox:hover { border-color: rgba(255, 185, 90, 190); }
QComboBox QAbstractItemView {
    background: #0b0c0e;
    color: #FFD9A0;
    border: 1px solid rgba(255, 160, 60, 90);
    selection-background-color: rgba(255, 150, 40, 80);
    outline: none;
}

QScrollBar:vertical { background: transparent; width: 7px; margin: 2px 0; }
QScrollBar::handle:vertical {
    background: rgba(255, 160, 60, 95); border-radius: 3px; min-height: 30px;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QScrollBar:horizontal { background: transparent; height: 7px; margin: 0 2px; }
QScrollBar::handle:horizontal { background: rgba(255, 160, 60, 85); border-radius: 3px; min-width: 30px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal { background: transparent; }
"""