"""Exile Advisor inspired dark gothic Path of Exile 2 theme and vector frame helpers."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF

from poe2_overlay.core.models import ItemRarity, Verdict

# Core PoE 2 Obsidian & Antique Bronze Palette
BG_DARK = "#171411"
BG_PANEL = "#201B17"
BG_PANEL_ALT = "#26201B"
BG_INPUT = "#15120F"
BORDER_BRONZE = "#5E4A32"
BORDER_GOLD = "#9E7E4E"
TEXT_GOLD = "#E5CCA0"
TEXT_BODY = "#D8CBB8"
TEXT_MUTED = "#988974"
ACCENT_GREEN = "#78C86A"
ACCENT_AMBER = "#E0AE4F"
ACCENT_RED = "#D9665B"

RARITY_COLORS: dict[ItemRarity, str] = {
    ItemRarity.NORMAL: "#C8C8C8",
    ItemRarity.MAGIC: "#8888FF",
    ItemRarity.RARE: "#F7E277",
    ItemRarity.UNIQUE: "#AF6025",
    ItemRarity.CURRENCY: "#AA9E82",
    ItemRarity.GEM: "#1BA29B",
    ItemRarity.QUEST: "#4AE63A",
    ItemRarity.UNKNOWN: "#D8CBB8",
}

VERDICT_STYLES: dict[Verdict, tuple[str, str, str]] = {
    # (badge_bg, badge_fg, border_color)
    Verdict.EQUIP: ("#1C3B22", "#8CE69B", "#4B9E5C"),
    Verdict.CRAFT: ("#17324A", "#7DD3FC", "#38BDF8"),
    Verdict.SIDEGRADE: ("#3F3014", "#F2C96B", "#B88B36"),
    Verdict.TRADE: ("#4A3512", "#F5D27A", "#C4973E"),
    Verdict.SALVAGE: ("#3D2A14", "#F5B971", "#C4843E"),
    Verdict.DISENCHANT: ("#311D47", "#D4A5FF", "#8B5CF6"),
    Verdict.SELL: ("#4A1C19", "#F29991", "#B54A42"),
    Verdict.EQUIPPED: ("#1B2E36", "#8BD3E6", "#4B8DA3"),
    Verdict.INFO: ("#2C231A", "#E5CCA0", "#8C6F45"),
}


def paint_gothic_corner_accents(
    painter: QPainter,
    rect: QRectF,
    accent_color: str = BORDER_GOLD,
) -> None:
    """Draw subtle antique-bronze PoE2 corner brackets and top-center diamond ornament."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    pen = QPen(QColor(accent_color), 1.4)
    painter.setPen(pen)

    x1, y1, x2, y2 = rect.left() + 3, rect.top() + 3, rect.right() - 3, rect.bottom() - 3
    arm = 14.0

    # Four L-shaped inner corner brackets
    corners = [
        ((x1, y1 + arm), (x1, y1), (x1 + arm, y1)),
        ((x2 - arm, y1), (x2, y1), (x2, y1 + arm)),
        ((x1, y2 - arm), (x1, y2), (x1 + arm, y2)),
        ((x2 - arm, y2), (x2, y2), (x2, y2 - arm)),
    ]
    for p1, p2, p3 in corners:
        painter.drawLine(QPointF(*p1), QPointF(*p2))
        painter.drawLine(QPointF(*p2), QPointF(*p3))

    # Small diamond emblem at top center
    cx = (x1 + x2) / 2.0
    diamond = QPolygonF(
        [
            QPointF(cx, y1 - 3.0),
            QPointF(cx + 5.0, y1 + 1.0),
            QPointF(cx, y1 + 5.0),
            QPointF(cx - 5.0, y1 + 1.0),
        ]
    )
    painter.setBrush(QColor("#2B2118"))
    painter.drawPolygon(diamond)
    painter.restore()


def build_popup_stylesheet(border_color: str) -> str:
    return f"""
    QFrame#OverlayCard {{
        background-color: rgba(23, 20, 17, 245);
        border: 1.5px solid {border_color};
        border-radius: 4px;
    }}
    QLabel {{
        color: {TEXT_BODY};
        font-family: "Segoe UI", sans-serif;
        background: transparent;
    }}
    QLabel#ItemTitle {{
        font-family: "Georgia", "Cambria", serif;
        font-size: 14.5px;
        font-weight: 700;
    }}
    QLabel#SubHeader {{
        font-size: 11px;
        color: {TEXT_MUTED};
    }}
    QLabel#StatsBox {{
        font-family: "Consolas", "Segoe UI", monospace;
        font-size: 11.5px;
        color: #F2E6D0;
        background-color: rgba(34, 28, 23, 215);
        border: 1px solid {BORDER_BRONZE};
        border-radius: 3px;
        padding: 6px 8px;
    }}
    QLabel#ModLine {{
        font-size: 11.5px;
        color: {TEXT_BODY};
    }}
    QLabel#SummaryLabel {{
        font-size: 11.5px;
        color: {TEXT_GOLD};
        background-color: rgba(32, 26, 21, 210);
        border: 1px solid rgba(94, 74, 50, 140);
        border-radius: 3px;
        padding: 6px 8px;
    }}
    QLabel#FooterMeta {{
        font-size: 10px;
        color: {TEXT_MUTED};
    }}
    QPushButton#CloseBtn {{
        background-color: transparent;
        color: {TEXT_MUTED};
        border: none;
        font-size: 13px;
        font-weight: 700;
        padding: 2px 6px;
        border-radius: 3px;
    }}
    QPushButton#CloseBtn:hover {{
        background-color: rgba(181, 74, 66, 95);
        color: #FFFFFF;
    }}
    """


def build_main_window_stylesheet() -> str:
    return f"""
    QFrame#MainShell {{
        background-color: {BG_DARK};
        border: 2px solid {BORDER_BRONZE};
        border-radius: 4px;
    }}
    QFrame#TitleBar {{
        background-color: #211B15;
        border-bottom: 1px solid {BORDER_BRONZE};
    }}
    QLabel#AppTitle {{
        font-family: "Georgia", "Cambria", serif;
        font-size: 14px;
        font-weight: 700;
        letter-spacing: 1px;
        color: {TEXT_GOLD};
        background: transparent;
    }}
    QLabel#ArmedStatus {{
        font-family: "Georgia", serif;
        font-style: italic;
        font-size: 11.5px;
        color: {ACCENT_GREEN};
        background: transparent;
    }}
    QPushButton#TitleBtn {{
        background: transparent;
        color: {TEXT_MUTED};
        border: none;
        font-size: 13px;
        padding: 3px 8px;
    }}
    QPushButton#TitleBtn:hover {{
        background-color: #332920;
        color: {TEXT_GOLD};
    }}
    QPushButton#TitleCloseBtn {{
        background: transparent;
        color: {TEXT_MUTED};
        border: none;
        font-size: 13px;
        padding: 3px 8px;
    }}
    QPushButton#TitleCloseBtn:hover {{
        background-color: #6B2620;
        color: #FFFFFF;
    }}
    QTabWidget::pane {{
        border: none;
        background-color: {BG_DARK};
    }}
    QTabBar::tab {{
        background-color: #1C1713;
        color: {TEXT_MUTED};
        border: 1px solid #3B2F21;
        border-bottom: none;
        padding: 6px 14px;
        margin-right: 3px;
        font-family: "Georgia", "Cambria", serif;
        font-size: 12px;
    }}
    QTabBar::tab:selected {{
        background-color: #2A231C;
        color: {TEXT_GOLD};
        border: 1px solid {BORDER_GOLD};
        border-bottom: 1px solid #2A231C;
    }}
    QTabBar::tab:hover:!selected {{
        background-color: #241E18;
        color: {TEXT_BODY};
    }}
    QFrame#SectionCard {{
        background-color: {BG_PANEL};
        border: 1px solid #3D3123;
        border-radius: 3px;
    }}
    QLabel#SectionTitle {{
        font-family: "Georgia", "Cambria", serif;
        font-size: 13.5px;
        font-weight: 700;
        color: {TEXT_GOLD};
        background: transparent;
    }}
    QLabel#Keycap {{
        font-family: "Consolas", monospace;
        font-size: 11.5px;
        font-weight: 700;
        color: {TEXT_GOLD};
        background-color: #161310;
        border: 1px solid {BORDER_BRONZE};
        border-radius: 3px;
        padding: 2px 8px;
    }}
    QLabel {{
        color: {TEXT_BODY};
        font-family: "Segoe UI", sans-serif;
        font-size: 12px;
        background: transparent;
    }}
    QLabel#MutedText {{
        color: {TEXT_MUTED};
        font-size: 11px;
    }}
    QLabel#WarnText {{
        color: {ACCENT_AMBER};
        font-size: 12px;
    }}
    QPushButton {{
        background-color: #28211A;
        color: {TEXT_GOLD};
        border: 1px solid {BORDER_BRONZE};
        border-radius: 3px;
        padding: 6px 12px;
        font-family: "Georgia", "Cambria", serif;
        font-size: 12px;
    }}
    QPushButton:hover {{
        background-color: #352B21;
        border-color: {BORDER_GOLD};
    }}
    QPushButton:pressed {{
        background-color: #1E1813;
    }}
    QComboBox, QSpinBox, QLineEdit {{
        background-color: {BG_INPUT};
        color: {TEXT_BODY};
        border: 1px solid {BORDER_BRONZE};
        border-radius: 3px;
        padding: 4px 8px;
        font-size: 12px;
    }}
    QComboBox:hover, QSpinBox:hover, QLineEdit:hover {{
        border-color: {BORDER_GOLD};
    }}
    QComboBox QAbstractItemView {{
        background-color: {BG_PANEL};
        color: {TEXT_BODY};
        selection-background-color: #3A2E22;
        selection-color: {TEXT_GOLD};
        border: 1px solid {BORDER_BRONZE};
    }}
    QCheckBox {{
        color: {TEXT_BODY};
        font-size: 12px;
        spacing: 8px;
    }}
    QCheckBox::indicator {{
        width: 15px;
        height: 15px;
        border: 1px solid {BORDER_BRONZE};
        background-color: {BG_INPUT};
        border-radius: 2px;
    }}
    QCheckBox::indicator:checked {{
        background-color: #7D623B;
        border-color: {TEXT_GOLD};
    }}
    QSlider::groove:horizontal {{
        height: 6px;
        background: #14110E;
        border: 1px solid #3D3123;
        border-radius: 2px;
    }}
    QSlider::handle:horizontal {{
        background: #9E7E4E;
        border: 1px solid #E5CCA0;
        width: 12px;
        margin: -4px 0;
        border-radius: 2px;
    }}
    QFrame#FooterBar {{
        background-color: #1D1814;
        border-top: 1px solid #3A2E20;
    }}
    """
