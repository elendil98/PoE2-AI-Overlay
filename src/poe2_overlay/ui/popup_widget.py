"""Frameless, always-on-top, strictly no-focus item evaluation popup (PoE 2 gothic theme)."""

from __future__ import annotations

from ctypes import wintypes

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QGuiApplication, QPainter
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from poe2_overlay.config import OverlayConfig
from poe2_overlay.core.models import EvalResult, ModType, ParsedItem, Verdict
from poe2_overlay.core.stat_extractor import map_item_class_to_slot
from poe2_overlay.ui.styles import (
    BORDER_GOLD,
    RARITY_COLORS,
    VERDICT_STYLES,
    build_popup_stylesheet,
    paint_gothic_corner_accents,
)
from poe2_overlay.win32.window_utils import (
    IS_WINDOWS,
    MA_NOACTIVATE,
    WM_MOUSEACTIVATE,
    apply_no_activate_overlay_styles,
    show_window_no_activate,
)


class _GothicCard(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._accent_color = BORDER_GOLD

    def set_accent_color(self, color: str) -> None:
        self._accent_color = color
        self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        paint_gothic_corner_accents(painter, QRectF(self.rect()), self._accent_color)
        painter.end()


class ItemPopupWidget(QWidget):
    """Top-right (configurable) item popup that never steals focus from Path of Exile 2."""

    equip_requested = Signal(object, object)  # (ParsedItem, Optional[str] slot_override)
    craft_advice_requested = Signal(object)  # ParsedItem

    def __init__(
        self,
        overlay_cfg: OverlayConfig,
        equip_hotkey: str = "F6",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._cfg = overlay_cfg
        self._equip_hotkey = equip_hotkey
        self._current_item: ParsedItem | None = None
        self._current_verdict: Verdict | None = None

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
        self.setFixedWidth(self._cfg.popup_width)

        self._auto_hide_timer = QTimer(self)
        self._auto_hide_timer.setSingleShot(True)
        self._auto_hide_timer.timeout.connect(self.hide)

        self._build_ui()

    def update_config(self, overlay_cfg: OverlayConfig, equip_hotkey: str | None = None) -> None:
        self._cfg = overlay_cfg
        if equip_hotkey is not None:
            self._equip_hotkey = equip_hotkey
            self._equip_btn.setText(f"Equip [{self._equip_hotkey}]")
        self.setWindowOpacity(self._cfg.opacity)
        self.setFixedWidth(self._cfg.popup_width)

    @property
    def current_item(self) -> ParsedItem | None:
        return self._current_item

    @property
    def current_verdict(self) -> Verdict | None:
        return self._current_verdict

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self._card = _GothicCard(self)
        self._card.setObjectName("OverlayCard")
        outer.addWidget(self._card)

        layout = QVBoxLayout(self._card)
        layout.setContentsMargins(14, 12, 14, 11)
        layout.setSpacing(6)

        # Row 1: Verdict badge + Close button
        top_row = QHBoxLayout()
        top_row.setSpacing(8)

        self._verdict_badge = QLabel("ITEM ANALYSIS")
        self._verdict_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        top_row.addWidget(self._verdict_badge)
        top_row.addStretch(1)

        self._close_btn = QPushButton("✕")
        self._close_btn.setObjectName("CloseBtn")
        self._close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._close_btn.clicked.connect(self.hide)
        top_row.addWidget(self._close_btn)
        layout.addLayout(top_row)

        # Row 2: Item Title & Subheader
        self._title_label = QLabel()
        self._title_label.setObjectName("ItemTitle")
        self._title_label.setWordWrap(True)
        layout.addWidget(self._title_label)

        self._subheader_label = QLabel()
        self._subheader_label.setObjectName("SubHeader")
        self._subheader_label.setWordWrap(True)
        layout.addWidget(self._subheader_label)

        # Row 3: Comparison Badge & Stat Deltas vs Equipped (only what PoE 2 doesn't show!)
        self._comparison_label = QLabel()
        self._comparison_label.setWordWrap(True)
        self._comparison_label.setStyleSheet(
            "font-family: 'Georgia', serif; font-size: 12px; font-weight: 700; color: #E5CCA0;"
        )
        self._comparison_label.hide()
        layout.addWidget(self._comparison_label)

        self._stats_label = QLabel()
        self._stats_label.setObjectName("StatsBox")
        self._stats_label.setWordWrap(True)
        self._stats_label.setTextFormat(Qt.TextFormat.RichText)
        self._stats_label.setToolTip(
            "vs Equip: direct % score delta vs your currently equipped item (post-Keystones).\n"
            "vs Build: % fit against your target build weights, uncapped res gaps & Blueprint slot goals.\n"
            "Matches Build: top 2-3 affixes driving the vs Build score."
        )
        layout.addWidget(self._stats_label)

        # Row 4: Mods preview
        self._mods_label = QLabel()
        self._mods_label.setObjectName("ModLine")
        self._mods_label.setWordWrap(True)
        self._mods_label.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(self._mods_label)

        # Row 5: Rune Potential + Summary / Evaluation note + Optional Trade Hint
        self._potential_label = QLabel()
        self._potential_label.setWordWrap(True)
        self._potential_label.setStyleSheet(
            "background-color: rgba(20, 48, 56, 215); color: #8AE8F5; "
            "border: 1px solid #3BA3B5; border-radius: 3px; padding: 4px 8px; "
            "font-size: 11px; font-weight: 600;"
        )
        self._potential_label.hide()
        layout.addWidget(self._potential_label)

        self._summary_label = QLabel()
        self._summary_label.setObjectName("SummaryLabel")
        self._summary_label.setWordWrap(True)
        layout.addWidget(self._summary_label)

        self._trade_label = QLabel()
        self._trade_label.setWordWrap(True)
        self._trade_label.setStyleSheet(
            "background-color: rgba(74, 53, 18, 210); color: #F5D27A; "
            "border: 1px solid #C4973E; border-radius: 3px; padding: 4px 8px; "
            "font-size: 11px; font-style: italic;"
        )
        self._trade_label.hide()
        layout.addWidget(self._trade_label)

        # Row 6: Footer metadata + No-Focus Equip / Multi-Slot buttons
        footer_row = QHBoxLayout()
        footer_row.setSpacing(6)
        self._footer_label = QLabel()
        self._footer_label.setObjectName("FooterMeta")
        footer_row.addWidget(self._footer_label, 1)

        self._slot_btn_container = QWidget(self._card)
        self._slot_btn_layout = QHBoxLayout(self._slot_btn_container)
        self._slot_btn_layout.setContentsMargins(0, 0, 0, 0)
        self._slot_btn_layout.setSpacing(4)
        self._slot_buttons: dict[str, QPushButton] = {}
        for slot_name, short_lbl in (
            ("Ring 1", "R1"),
            ("Ring 2", "R2"),
            ("Charm 1", "C1"),
            ("Charm 2", "C2"),
            ("Charm 3", "C3"),
        ):
            btn = QPushButton(short_lbl)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(f"Equip into {slot_name}")
            btn.clicked.connect(lambda _checked=False, s=slot_name: self._on_equip_clicked(s))
            btn.hide()
            self._slot_btn_layout.addWidget(btn)
            self._slot_buttons[slot_name] = btn
        footer_row.addWidget(self._slot_btn_container)

        self._equip_btn = QPushButton(f"Equip [{self._equip_hotkey}]")
        self._equip_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._equip_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._equip_btn.setStyleSheet(
            "QPushButton { background-color: #263322; color: #A6E89A; "
            "border: 1px solid #4B7A43; border-radius: 3px; padding: 3px 9px; "
            "font-family: 'Georgia', serif; font-size: 11px; font-weight: 700; }"
            "QPushButton:hover { background-color: #32452D; border-color: #78C86A; }"
        )
        self._equip_btn.clicked.connect(lambda _checked=False: self._on_equip_clicked(None))
        footer_row.addWidget(self._equip_btn)
        layout.addLayout(footer_row)

    def _on_equip_clicked(self, slot_override: str | None = None) -> None:
        if self._current_item is not None:
            if slot_override is None and self._current_verdict == Verdict.EQUIPPED:
                self.craft_advice_requested.emit(self._current_item)
            else:
                self.equip_requested.emit(self._current_item, slot_override)

    def show_equip_confirmation(self, slot_name: str) -> None:
        self._summary_label.setText(
            f"✓ Equipped to {slot_name} — Resistances & Attribute margins updated!"
        )
        self._summary_label.show()
        if self._cfg.auto_hide_ms > 0:
            self._auto_hide_timer.start(3500)

    def show_item(self, item: ParsedItem, result: EvalResult) -> None:
        self._current_item = item
        self._current_verdict = result.verdict

        badge_bg, badge_fg, border_color = VERDICT_STYLES[result.verdict]
        self._card.setStyleSheet(build_popup_stylesheet(border_color))
        self._card.set_accent_color(border_color)

        self._verdict_badge.setText(result.verdict.value)
        self._verdict_badge.setStyleSheet(
            f"background-color: {badge_bg}; color: {badge_fg}; "
            "font-family: 'Georgia', serif; font-size: 11px; font-weight: 700; "
            f"letter-spacing: 0.6px; padding: 3px 9px; border: 1px solid {border_color}; border-radius: 3px;"
        )

        rarity_color = RARITY_COLORS.get(item.rarity, "#E5CCA0")
        self._title_label.setText(item.display_title)
        self._title_label.setStyleSheet(
            f"color: {rarity_color}; font-family: 'Georgia', serif; font-size: 14.5px; font-weight: 700;"
        )

        meta_parts = [item.item_class]
        if item.item_level:
            meta_parts.append(f"iLvl {item.item_level}")
        if item.quality:
            meta_parts.append(f"Qual +{item.quality}%")
        if item.sockets:
            meta_parts.append(f"Sockets: {item.sockets}")
        if item.corrupted:
            meta_parts.append("Corrupted")
        if item.unidentified:
            meta_parts.append("Unidentified")
        self._subheader_label.setText("  •  ".join(meta_parts))

        if result.comparison_badge:
            self._comparison_label.setText(result.comparison_badge)
            self._comparison_label.setStyleSheet(
                f"font-family: 'Georgia', serif; font-size: 12px; font-weight: 700; color: {badge_fg};"
            )
            self._comparison_label.show()
        else:
            self._comparison_label.hide()

        stats_html = self._format_deltas_or_dps(item, result)
        if stats_html:
            self._stats_label.setText(stats_html)
            self._stats_label.show()
        else:
            self._stats_label.hide()

        self._update_equip_buttons(item, result)

        mods_html = self._format_mods_html(item)
        if mods_html:
            self._mods_label.setText(mods_html)
            self._mods_label.show()
        else:
            self._mods_label.hide()

        if result.potential_note:
            self._potential_label.setText(f"✦ {result.potential_note}")
            self._potential_label.show()
        else:
            self._potential_label.hide()

        if result.summary:
            self._summary_label.setText(result.summary)
            self._summary_label.show()
        else:
            self._summary_label.hide()

        if result.trade_hint:
            is_craft_view = (result.comparison_badge or "").startswith("CRAFT ADVICE")
            prefix = "Next step" if is_craft_view else "Market note"
            self._trade_label.setText(f"{prefix}: {result.trade_hint}")
            self._trade_label.show()
        else:
            self._trade_label.hide()

        self._footer_label.setText(
            f"Source: {result.source.upper()}  •  Tokens: {result.tokens_used}  •  ID: {item.item_hash[:8]}"
        )

        self.adjustSize()
        self._position_popup()

        self.show()
        apply_no_activate_overlay_styles(int(self.winId()), click_through=False)
        show_window_no_activate(int(self.winId()))

        if self._cfg.auto_hide_ms > 0:
            self._auto_hide_timer.start(self._cfg.auto_hide_ms)

    def _format_deltas_or_dps(self, item: ParsedItem, result: EvalResult) -> str:
        """Show stat deltas vs currently equipped item (and computed weapon DPS, which PoE 2 hides)."""
        lines: list[str] = []

        if item.weapon and item.weapon.total_dps > 0:
            w = item.weapon
            dps_parts = [f"<b>DPS {w.total_dps:.1f}</b>"]
            if w.pdps > 0:
                dps_parts.append(f"pDPS {w.pdps:.1f}")
            if w.edps > 0:
                dps_parts.append(f"eDPS {w.edps:.1f}")
            lines.append("  |  ".join(dps_parts))

        if result.vs_equip_pct is not None or result.vs_build_pct is not None:
            metric_parts: list[str] = []
            if result.vs_equip_pct is not None:
                c_eq = "#78C86A" if result.vs_equip_pct > 0 else ("#E0756C" if result.vs_equip_pct < 0 else "#E5CCA0")
                metric_parts.append(
                    f'vs Equip: <span style="color:{c_eq};"><b>{result.vs_equip_pct:+d}%</b></span>'
                )
            if result.vs_build_pct is not None:
                c_bd = "#78C86A" if result.vs_build_pct > 0 else ("#E0756C" if result.vs_build_pct < 0 else "#E5CCA0")
                metric_parts.append(
                    f'vs Build: <span style="color:{c_bd};"><b>{result.vs_build_pct:+d}%</b></span>'
                )
            lines.append("  ·  ".join(metric_parts))
            if result.build_fit_reasons:
                safe_reasons = ", ".join(
                    r.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                    for r in result.build_fit_reasons[:3]
                )
                lines.append(
                    f'<span style="color:#B9AC98; font-size:10.5px;">Matches Build: {safe_reasons}</span>'
                )

        if result.stat_deltas:
            colored: list[str] = []
            for d in result.stat_deltas:
                if " +" in d or "(+" in d:
                    colored.append(f'<span style="color:#78C86A;">{d}</span>')
                elif " -" in d or "(-" in d:
                    colored.append(f'<span style="color:#E0756C;">{d}</span>')
                else:
                    colored.append(f'<span style="color:#E5CCA0;">{d}</span>')
            lines.append("vs Equipped: " + "  ·  ".join(colored))

        return "<br/>".join(lines)

    @staticmethod
    def _tier_color(tier: int) -> str:
        """Color-code PoE 2 affix tiers: T1 = top gold/orange, T2-T3 = green, T4-T5 = blue, T6+ = gray."""
        if tier <= 1:
            return "#FF9F43"
        if tier <= 3:
            return "#5CD67A"
        if tier <= 5:
            return "#6EC1E4"
        return "#8C8275"

    def _format_mods_html(self, item: ParsedItem, max_mods: int = 8) -> str:
        if not item.mods:
            return ""
        rendered: list[str] = []
        for mod in item.mods[:max_mods]:
            safe_text = (
                mod.text.replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
            )
            if mod.mod_type == ModType.RUNE:
                rendered.append(
                    f'<span style="color:#67C7E8;">◆ <b>[Rune]</b> {safe_text}</span>'
                )
            elif mod.mod_type == ModType.IMPLICIT:
                rendered.append(
                    f'<span style="color:#E5C068;">◆ <b>[Imp]</b> {safe_text}</span>'
                )
            elif mod.mod_type == ModType.UNIQUE:
                rendered.append(
                    f'<span style="color:#C86A28;">◆</span> '
                    f'<span style="color:#E5C8A6;">{safe_text}</span>'
                )
            elif mod.tier is not None:
                t_color = self._tier_color(mod.tier)
                kind_prefix = f"{mod.affix_kind} " if mod.affix_kind else ""
                rendered.append(
                    f'<span style="color:{t_color};"><b>[{kind_prefix}T{mod.tier}]</b></span> '
                    f'<span style="color:{t_color};">{safe_text}</span>'
                )
            else:
                rendered.append(f'<span style="color:#C8BCA8;">◆ {safe_text}</span>')

        if len(item.mods) > max_mods:
            rendered.append(
                f'<span style="color:#988974;">... +{len(item.mods) - max_mods} more modifiers</span>'
            )
        return "<br/>".join(rendered)

    def _position_popup(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()

        if self._cfg.popup_position == "top_right":
            x = geo.right() - self.width() - self._cfg.margin_x
            y = geo.top() + self._cfg.margin_y
        elif self._cfg.popup_position == "top_left":
            x = geo.left() + self._cfg.margin_x
            y = geo.top() + self._cfg.margin_y
        else:
            pos = QCursor.pos()
            x = min(pos.x() + 18, geo.right() - self.width() - 12)
            y = min(pos.y() + 18, geo.bottom() - self.height() - 12)

        self.move(x, y)

    def _update_equip_buttons(self, item: ParsedItem, result: EvalResult) -> None:
        for btn in self._slot_buttons.values():
            btn.hide()

        if result.verdict == Verdict.EQUIPPED:
            self._equip_btn.setText(f"Craft Advice [{self._equip_hotkey}]")
            self._equip_btn.setStyleSheet(
                "QPushButton { background-color: #163038; color: #7EE3F0; "
                "border: 1px solid #3BA3B5; border-radius: 3px; padding: 3px 9px; "
                "font-family: 'Georgia', serif; font-size: 11px; font-weight: 700; }"
                "QPushButton:hover { background-color: #1F4450; border-color: #9EEFF9; }"
            )
            self._equip_btn.show()
            return

        if (result.comparison_badge or "").startswith("CRAFT ADVICE"):
            self._equip_btn.hide()
            return

        self._equip_btn.setText(f"Equip [{self._equip_hotkey}]")
        self._equip_btn.setStyleSheet(
            "QPushButton { background-color: #263322; color: #A6E89A; "
            "border: 1px solid #4B7A43; border-radius: 3px; padding: 3px 9px; "
            "font-family: 'Georgia', serif; font-size: 11px; font-weight: 700; }"
            "QPushButton:hover { background-color: #32452D; border-color: #78C86A; }"
        )

        mapped = map_item_class_to_slot(item.item_class)
        badge_txt = result.comparison_badge or ""

        if mapped == "Charm 1":
            self._equip_btn.hide()
            for slot_name, short_lbl in (("Charm 1", "C1"), ("Charm 2", "C2"), ("Charm 3", "C3")):
                btn = self._slot_buttons[slot_name]
                is_rec = slot_name in badge_txt
                btn.setText(f"{short_lbl}★" if is_rec else short_lbl)
                btn.setStyleSheet(
                    "QPushButton { background-color: #263322; color: #A6E89A; border: 1px solid #5EA852; "
                    "border-radius: 3px; padding: 3px 7px; font-family: 'Georgia', serif; font-size: 11px; font-weight: 700; }"
                    "QPushButton:hover { background-color: #32452D; }"
                    if is_rec
                    else "QPushButton { background-color: #28211A; color: #E5CCA0; border: 1px solid #5E4A32; "
                    "border-radius: 3px; padding: 3px 7px; font-family: 'Georgia', serif; font-size: 11px; }"
                    "QPushButton:hover { background-color: #362C22; border-color: #9E7E4E; }"
                )
                btn.show()
        elif mapped == "Ring 1":
            self._equip_btn.hide()
            for slot_name, short_lbl in (("Ring 1", "R1"), ("Ring 2", "R2")):
                btn = self._slot_buttons[slot_name]
                is_rec = slot_name in badge_txt
                btn.setText(f"{short_lbl}★" if is_rec else short_lbl)
                btn.setStyleSheet(
                    "QPushButton { background-color: #263322; color: #A6E89A; border: 1px solid #5EA852; "
                    "border-radius: 3px; padding: 3px 8px; font-family: 'Georgia', serif; font-size: 11px; font-weight: 700; }"
                    "QPushButton:hover { background-color: #32452D; }"
                    if is_rec
                    else "QPushButton { background-color: #28211A; color: #E5CCA0; border: 1px solid #5E4A32; "
                    "border-radius: 3px; padding: 3px 8px; font-family: 'Georgia', serif; font-size: 11px; }"
                    "QPushButton:hover { background-color: #362C22; border-color: #9E7E4E; }"
                )
                btn.show()
        else:
            self._equip_btn.show()

    def enterEvent(self, event) -> None:
        self._auto_hide_timer.stop()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if self._cfg.auto_hide_ms > 0:
            self._auto_hide_timer.start(self._cfg.auto_hide_ms)
        super().leaveEvent(event)

    def nativeEvent(self, eventType, message):
        if IS_WINDOWS and eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_MOUSEACTIVATE:
                return True, MA_NOACTIVATE
        return super().nativeEvent(eventType, message)
