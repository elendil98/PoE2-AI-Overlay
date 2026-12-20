"""Collapsible, strictly no-focus in-game Side HUD (Exile Advisor / ePOE gothic style)."""

from __future__ import annotations

from ctypes import wintypes

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QGuiApplication, QPainter
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from poe2_overlay.config import OverlayConfig
from poe2_overlay.core.models import BuildProfile, EquippedGearState, Verdict
from poe2_overlay.ui.styles import (
    ACCENT_AMBER,
    ACCENT_GREEN,
    ACCENT_RED,
    BORDER_BRONZE,
    BORDER_GOLD,
    TEXT_BODY,
    TEXT_GOLD,
    TEXT_MUTED,
    VERDICT_STYLES,
    paint_gothic_corner_accents,
)
from poe2_overlay.win32.window_utils import (
    IS_WINDOWS,
    MA_NOACTIVATE,
    WM_MOUSEACTIVATE,
    apply_no_activate_overlay_styles,
    show_window_no_activate,
)


class _HudCard(QFrame):
    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        paint_gothic_corner_accents(painter, QRectF(self.rect()), BORDER_GOLD)
        painter.end()


def _build_hud_stylesheet() -> str:
    return f"""
    QFrame#HudCard {{
        background-color: rgba(21, 18, 15, 236);
        border: 1.5px solid {BORDER_BRONZE};
        border-radius: 4px;
    }}
    QLabel {{
        color: {TEXT_BODY};
        font-family: "Segoe UI", sans-serif;
        font-size: 11px;
        background: transparent;
    }}
    QLabel#HudTitle {{
        font-family: "Georgia", "Cambria", serif;
        font-size: 12.5px;
        font-weight: 700;
        color: {TEXT_GOLD};
    }}
    QLabel#HudSection {{
        font-family: "Georgia", "Cambria", serif;
        font-size: 11px;
        font-weight: 700;
        color: {TEXT_GOLD};
        padding-top: 2px;
    }}
    QLabel#HudMuted {{
        font-size: 10px;
        color: {TEXT_MUTED};
    }}
    QLabel#HudBox {{
        background-color: rgba(31, 26, 21, 200);
        border: 1px solid #3B2F21;
        border-radius: 3px;
        padding: 5px 7px;
        font-size: 10.5px;
    }}
    QPushButton#HudBtn {{
        background-color: #28211A;
        color: {TEXT_GOLD};
        border: 1px solid {BORDER_BRONZE};
        border-radius: 3px;
        padding: 3px 8px;
        font-family: "Georgia", serif;
        font-size: 10.5px;
    }}
    QPushButton#HudBtn:hover {{
        background-color: #362C22;
        border-color: {BORDER_GOLD};
    }}
    QPushButton#HudClose {{
        background: transparent;
        color: {TEXT_MUTED};
        border: none;
        font-size: 12px;
        font-weight: 700;
        padding: 1px 5px;
    }}
    QPushButton#HudClose:hover {{
        color: #FFFFFF;
        background-color: rgba(181, 74, 66, 95);
        border-radius: 3px;
    }}
    """


class SideHudPanel(QWidget):
    """Collapsible side HUD showing Resistances vs Cap, Attr margins, Weakest slots & Recent history."""

    sync_requested = Signal()
    vendor_regex_requested = Signal()

    def __init__(self, overlay_cfg: OverlayConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._cfg = overlay_cfg

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setWindowOpacity(self._cfg.opacity)
        self.setFixedWidth(290)

        self._res_bars: dict[str, tuple[QProgressBar, QLabel]] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self._card = _HudCard(self)
        self._card.setObjectName("HudCard")
        self._card.setStyleSheet(_build_hud_stylesheet())
        outer.addWidget(self._card)

        lay = QVBoxLayout(self._card)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(6)

        # Header
        hdr = QHBoxLayout()
        self._title_lbl = QLabel("POE2 HUD · No Build")
        self._title_lbl.setObjectName("HudTitle")
        hdr.addWidget(self._title_lbl, 1)

        close_btn = QPushButton("✕")
        close_btn.setObjectName("HudClose")
        close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        close_btn.clicked.connect(self.hide)
        hdr.addWidget(close_btn)
        lay.addLayout(hdr)

        # Live Zone / Area Level / Deaths (from read-only Client.txt)
        self._zone_lbl = QLabel("")
        self._zone_lbl.setObjectName("HudMuted")
        self._zone_lbl.setWordWrap(True)
        self._zone_lbl.hide()
        lay.addWidget(self._zone_lbl)

        # Compact GGG Sync & Active Keystones badge
        self._ggg_sync_lbl = QLabel("")
        self._ggg_sync_lbl.setObjectName("HudMuted")
        self._ggg_sync_lbl.setWordWrap(True)
        self._ggg_sync_lbl.hide()
        lay.addWidget(self._ggg_sync_lbl)

        # Resistances Section
        res_hdr = QLabel("Resistances vs Cap")
        res_hdr.setObjectName("HudSection")
        lay.addWidget(res_hdr)

        res_specs = [
            ("fire", "Fire", "#C94A38"),
            ("cold", "Cold", "#4A90C9"),
            ("lightning", "Light", "#D4AE3F"),
            ("chaos", "Chaos", "#9B59B6"),
        ]
        for key, label_txt, bar_color in res_specs:
            row = QHBoxLayout()
            row.setSpacing(6)
            lbl = QLabel(label_txt)
            lbl.setFixedWidth(34)
            bar = QProgressBar()
            bar.setRange(0, 75)
            bar.setTextVisible(False)
            bar.setFixedHeight(8)
            bar.setStyleSheet(
                f"QProgressBar {{ background-color: #14110E; border: 1px solid #3B2F21; border-radius: 2px; }}"
                f"QProgressBar::chunk {{ background-color: {bar_color}; border-radius: 1px; }}"
            )
            val_lbl = QLabel("0%")
            val_lbl.setFixedWidth(44)
            val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

            row.addWidget(lbl)
            row.addWidget(bar, 1)
            row.addWidget(val_lbl)
            lay.addLayout(row)
            self._res_bars[key] = (bar, val_lbl)

        # Attribute Margins
        attr_hdr = QLabel("Attribute Margins")
        attr_hdr.setObjectName("HudSection")
        lay.addWidget(attr_hdr)

        self._attr_lbl = QLabel("Str —  ·  Dex —  ·  Int —")
        self._attr_lbl.setObjectName("HudBox")
        self._attr_lbl.setTextFormat(Qt.TextFormat.RichText)
        self._attr_lbl.setWordWrap(True)
        lay.addWidget(self._attr_lbl)

        # To Upgrade (Build Goals)
        up_hdr = QLabel("To Upgrade (Build Goals)")
        up_hdr.setObjectName("HudSection")
        lay.addWidget(up_hdr)

        self._upgrade_lbl = QLabel("Import a build or synthesize a Blueprint.")
        self._upgrade_lbl.setObjectName("HudBox")
        self._upgrade_lbl.setTextFormat(Qt.TextFormat.RichText)
        self._upgrade_lbl.setWordWrap(True)
        lay.addWidget(self._upgrade_lbl)

        # Recent Inspected Items
        hist_hdr = QLabel("Recent Inspected Items")
        hist_hdr.setObjectName("HudSection")
        lay.addWidget(hist_hdr)

        self._history_lbl = QLabel("No items inspected yet.")
        self._history_lbl.setObjectName("HudBox")
        self._history_lbl.setTextFormat(Qt.TextFormat.RichText)
        self._history_lbl.setWordWrap(True)
        lay.addWidget(self._history_lbl)

        # Session Token Counter + Sync Button
        foot = QHBoxLayout()
        foot.setSpacing(6)
        self._token_lbl = QLabel("0-tok: 0  ·  AI: 0 (0 tok)")
        self._token_lbl.setObjectName("HudMuted")
        foot.addWidget(self._token_lbl, 1)

        vendor_btn = QPushButton("Vendor")
        vendor_btn.setObjectName("HudBtn")
        vendor_btn.setToolTip("Copy <=50-char Smart Vendor/Stash Regex to clipboard")
        vendor_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        vendor_btn.clicked.connect(self.vendor_regex_requested.emit)
        foot.addWidget(vendor_btn)

        sync_btn = QPushButton("Sync")
        sync_btn.setObjectName("HudBtn")
        sync_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        sync_btn.clicked.connect(self.sync_requested.emit)
        foot.addWidget(sync_btn)
        lay.addLayout(foot)

    def refresh(
        self,
        profile: BuildProfile | None,
        gear: EquippedGearState,
        recent_items: list[dict[str, object]],
        zero_token_hits: int,
        ai_calls: int,
        session_tokens: int,
        upgrade_goals: list[str] | None = None,
        zone_text: str = "",
        ggg_sync_text: str = "",
    ) -> None:
        if zone_text:
            self._zone_lbl.setText(zone_text)
            self._zone_lbl.show()
        else:
            self._zone_lbl.hide()
        if ggg_sync_text:
            self._ggg_sync_lbl.setText(ggg_sync_text)
            self._ggg_sync_lbl.show()
        else:
            self._ggg_sync_lbl.hide()
        if profile is not None:
            ch = profile.character
            self._title_lbl.setText(f"{ch.name} · Lvl {ch.level}")

            for elem, (bar, val_lbl) in self._res_bars.items():
                cur = profile.res_totals.get(elem, 0)
                cap = profile.res_caps.get(elem, 75)
                bar.setMaximum(max(1, cap))
                bar.setValue(max(0, min(cap, cur)))
                color = ACCENT_GREEN if cur >= cap else (ACCENT_AMBER if cur >= 35 else ACCENT_RED)
                val_lbl.setStyleSheet(f"color: {color}; font-weight: 700; font-size: 10.5px;")
                val_lbl.setText(f"{cur}%")

            am = profile.attr_margins
            attr_parts = []
            for a_key, a_lbl in (("str", "STR"), ("dex", "DEX"), ("int", "INT")):
                m = am.get(a_key, 0)
                c = ACCENT_RED if m < 0 else (ACCENT_AMBER if m <= 10 else ACCENT_GREEN)
                attr_parts.append(f'{a_lbl} <span style="color:{c};"><b>{m:+d}</b></span>')

            self._attr_lbl.setText("  ·  ".join(attr_parts))

            if upgrade_goals:
                g_lines = [
                    f'<span style="color:{TEXT_GOLD};">★</span> '
                    f'{g.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")}'
                    for g in upgrade_goals[:3]
                ]
                self._upgrade_lbl.setText("<br/>".join(g_lines))
            else:
                self._upgrade_lbl.setText(
                    f'<span style="color:{ACCENT_GREEN};">✓ All key targets look solid!</span>'
                )
        else:
            self._title_lbl.setText("POE2 HUD · No Build")
            self._upgrade_lbl.setText(
                f'<span style="color:{TEXT_MUTED};">Add a build in My Gear or Build &amp; Guides.</span>'
            )

        if recent_items:
            rows_html: list[str] = []
            for entry in recent_items[:7]:
                v_str = str(entry.get("verdict", "INFO"))
                title = str(entry.get("item_title", "Item"))
                if len(title) > 28:
                    title = title[:27] + "…"
                safe_title = title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                try:
                    v_enum = Verdict(v_str)
                    _bg, fg, _bd = VERDICT_STYLES[v_enum]
                except ValueError:
                    fg = TEXT_BODY
                short_tag = {
                    "EQUIP": "EQP",
                    "CRAFT / REGAL": "CRF",
                    "SIDEGRADE": "SID",
                    "KEEP FOR TRADE": "TRD",
                    "SALVAGE": "SLV",
                    "DISENCHANT": "DIS",
                    "SELL (GOLD)": "SLL",
                    "CURRENTLY EQUIPPED": "OWN",
                }.get(v_str, "INF")
                rows_html.append(
                    f'<span style="color:{fg};"><b>[{short_tag}]</b></span> {safe_title}'
                )
            self._history_lbl.setText("<br/>".join(rows_html))
        else:
            self._history_lbl.setText(
                f'<span style="color:{TEXT_MUTED};">Press F5 on any item to inspect.</span>'
            )

        self._token_lbl.setText(
            f"0-tok: {zero_token_hits}  ·  AI: {ai_calls} ({session_tokens} tok)"
        )
        self.adjustSize()

    def toggle_no_focus(self) -> None:
        if self.isVisible():
            self.hide()
            return
        self.adjustSize()
        self._position_left()
        self.show()
        apply_no_activate_overlay_styles(int(self.winId()), click_through=False)
        show_window_no_activate(int(self.winId()))

    def _position_left(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        x = geo.left() + 16
        y = geo.top() + 80
        self.move(x, y)

    def nativeEvent(self, eventType, message):
        if IS_WINDOWS and eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_MOUSEACTIVATE:
                return True, MA_NOACTIVATE
        return super().nativeEvent(eventType, message)
