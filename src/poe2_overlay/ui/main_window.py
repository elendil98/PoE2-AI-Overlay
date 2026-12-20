"""Exile Advisor inspired gothic PoE 2 main window with Home, My Gear, Hotkeys, and Settings tabs."""

from __future__ import annotations

from ctypes import wintypes

from PySide6.QtCore import QPoint, QRectF, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QCursor, QDesktopServices, QGuiApplication, QPainter, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizeGrip,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from poe2_overlay.ai.gemini_provider import (
    load_cached_gemini_models,
    pick_best_replacement,
    rank_models_for_judge,
    rank_models_for_primary,
)
from poe2_overlay.config import (
    ANOMALIES_LOG_PATH,
    APP_ICON_PATH,
    AppConfig,
    get_gemini_api_key,
    load_class_skills,
    save_gemini_api_key,
)
from poe2_overlay.core.anomalies_log import (
    count_anomalies,
    count_unjudged_scans,
    ensure_anomalies_log,
    ensure_scan_history_log,
)
from poe2_overlay.core.logging_setup import LOG_FILE_PATH
from poe2_overlay.core.models import (
    CANONICAL_SLOTS,
    BuildBlueprint,
    BuildProfile,
    BuildTraits,
    CharacterSummary,
    EquippedGearState,
    GuidanceMode,
    ReferenceBuild,
)
from poe2_overlay.core.readiness import compute_profile_readiness
from poe2_overlay.sync.build_advisor import (
    MAX_REFS_BY_MODE,
    WEAPON_STYLE_OPTIONS,
    ProgressionRoadmap,
    url_to_reference_build,
)
from poe2_overlay.tree_diff import PassiveTreeDiff, compute_tree_diff, load_tree_node_lookup
from poe2_overlay.win32.window_utils import IS_WINDOWS
from poe2_overlay.quest_rewards import (
    POE2_QUEST_REWARDS,
    compute_quest_reward_totals,
    default_quest_rewards_state,
    format_quest_totals_summary,
)
from poe2_overlay.sync.pob_importer import BuildImportResult
from poe2_overlay.sync.vendor_search import PRESET_LABELS, VendorPreset, generate_vendor_search
from poe2_overlay.ui.styles import (
    ACCENT_AMBER,
    ACCENT_GREEN,
    ACCENT_RED,
    BORDER_GOLD,
    TEXT_BODY,
    TEXT_GOLD,
    build_main_window_stylesheet,
    paint_gothic_corner_accents,
)
from poe2_overlay.ui.workers import (
    BlueprintSynthWorker as _BlueprintSynthWorker,
    BuildImportWorker as _BuildImportWorker,
    BuildSearchWorker as _BuildSearchWorker,
    ModelConnectionTestWorker as _ModelConnectionTestWorker,
    ModelDiscoveryWorker as _ModelDiscoveryWorker,
    ProgressionRoadmapWorker as _ProgressionRoadmapWorker,
    TreeDbSyncWorker as _TreeDbSyncWorker,
)

SINGLE_KEY_OPTIONS = [
    "F1",
    "F2",
    "F3",
    "F4",
    "F5",
    "F6",
    "F7",
    "F8",
    "F9",
    "F10",
    "F11",
    "F12",
    "Insert",
    "Delete",
    "Home",
    "End",
    "PageUp",
    "PageDown",
    "Pause",
]


class _GothicShell(QFrame):
    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        paint_gothic_corner_accents(painter, QRectF(self.rect()), BORDER_GOLD)
        painter.end()


class AdvisorMainWindow(QWidget):
    """Main configuration & overview window opened on startup (hides to tray on close)."""

    config_updated = Signal(AppConfig)
    toggle_hud_requested = Signal()
    build_imported = Signal(object)  # emits BuildImportResult
    build_focus_updated = Signal(str, list)  # (archetype, active_skills)
    slot_clear_requested = Signal(str)  # emits canonical slot name
    profile_switched = Signal(str)
    profile_created = Signal(str)
    profile_renamed = Signal(str, str)  # (old_name, new_name)
    profile_deleted = Signal(str)
    blueprint_synthesized = Signal(object)  # BuildBlueprint
    passive_node_added = Signal(int, str)  # (node_id, name)
    quest_rewards_saved = Signal(dict)  # reward_id -> {enabled, choice}
    poeninja_url_saved = Signal(str)

    def __init__(self, config: AppConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._config = config
        self._drag_pos: QPoint | None = None
        self._active_workers: set[QThread] = set()
        self._current_character: CharacterSummary | None = None
        self._current_profile: BuildProfile | None = None
        self._current_gear: EquippedGearState | None = None
        self._class_skills_catalog: dict[str, list[str]] = load_class_skills()
        self._skill_checkboxes: dict[str, QCheckBox] = {}
        self._trait_checkboxes: list[tuple[str, str, QCheckBox]] = []  # (category, label, cb)
        self._ref_builds: list[ReferenceBuild] = []
        self._search_results: list[ReferenceBuild] = []
        self._verified_gemini_models: list[str] = []
        self._target_node_ids: list[int] = []
        self._last_tree_diff: PassiveTreeDiff | None = None
        self._current_blueprint: BuildBlueprint | None = None
        self._quest_widgets: dict[str, tuple[QCheckBox, QComboBox | None, QLabel, object]] = {}

        # Debounced config persistence (prevents disk write storm on window resize / opacity slider)
        self._save_cfg_timer = QTimer(self)
        self._save_cfg_timer.setSingleShot(True)
        self._save_cfg_timer.setInterval(400)
        self._save_cfg_timer.timeout.connect(self._config.save)

        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumSize(780, 540)

        # Smart initial sizing (1180x760 default, clamped to 88% of available screen on smaller monitors)
        target_w = self._config.overlay.window_width
        target_h = self._config.overlay.window_height
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            target_w = min(target_w, int(geo.width() * 0.88))
            target_h = min(target_h, int(geo.height() * 0.88))
        self.resize(max(780, target_w), max(540, target_h))
        self.setWindowOpacity(self._config.overlay.window_opacity)

        self._build_ui()
        self.setStyleSheet(build_main_window_stylesheet())
        self._sync_ui_from_config()
        self._refresh_readiness_panel(self._current_profile, self._current_blueprint)
        if get_gemini_api_key():
            QTimer.singleShot(400, lambda: self.refresh_gemini_models(silent=True))

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self._shell = _GothicShell(self)
        self._shell.setObjectName("MainShell")
        outer.addWidget(self._shell)

        root = QVBoxLayout(self._shell)
        root.setContentsMargins(2, 2, 2, 2)
        root.setSpacing(0)

        # --- Custom Gothic Title Bar ---
        title_bar = QFrame(self._shell)
        title_bar.setObjectName("TitleBar")
        title_bar.setFixedHeight(40)
        tb_layout = QHBoxLayout(title_bar)
        tb_layout.setContentsMargins(12, 0, 10, 0)
        tb_layout.setSpacing(8)

        if APP_ICON_PATH.exists():
            icon_lbl = QLabel()
            pix = QPixmap(str(APP_ICON_PATH)).scaled(
                22,
                22,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            icon_lbl.setPixmap(pix)
            tb_layout.addWidget(icon_lbl)

        title_lbl = QLabel("POE2 AI-OVERLAY  ·  POE2")
        title_lbl.setObjectName("AppTitle")
        tb_layout.addWidget(title_lbl)
        tb_layout.addStretch(1)

        self._armed_label = QLabel()
        self._armed_label.setObjectName("ArmedStatus")
        tb_layout.addWidget(self._armed_label)

        min_btn = QPushButton("—")
        min_btn.setObjectName("TitleBtn")
        min_btn.setToolTip("Minimize")
        min_btn.clicked.connect(self.showMinimized)
        tb_layout.addWidget(min_btn)

        close_btn = QPushButton("✕")
        close_btn.setObjectName("TitleCloseBtn")
        close_btn.setToolTip("Hide to System Tray")
        close_btn.clicked.connect(self.hide)
        tb_layout.addWidget(close_btn)

        root.addWidget(title_bar)

        # --- Character Profile Bar + Tabs Area ---
        content_wrap = QWidget(self._shell)
        content_layout = QVBoxLayout(content_wrap)
        content_layout.setContentsMargins(16, 10, 16, 10)
        content_layout.setSpacing(8)

        prof_bar = QHBoxLayout()
        prof_bar.setSpacing(8)
        prof_lbl = QLabel("Character Profile:")
        prof_lbl.setObjectName("MutedText")
        prof_bar.addWidget(prof_lbl)

        self._profile_combo = QComboBox()
        self._profile_combo.setMinimumWidth(170)
        self._profile_combo.currentTextChanged.connect(self._on_profile_combo_changed)
        prof_bar.addWidget(self._profile_combo)

        new_prof_btn = QPushButton("+ New")
        new_prof_btn.setToolTip("Create a new character profile")
        new_prof_btn.clicked.connect(self._prompt_new_profile)
        prof_bar.addWidget(new_prof_btn)

        rename_prof_btn = QPushButton("Rename")
        rename_prof_btn.setToolTip("Rename the currently selected profile")
        rename_prof_btn.clicked.connect(self._prompt_rename_profile)
        prof_bar.addWidget(rename_prof_btn)

        self._del_prof_btn = QPushButton("Delete")
        self._del_prof_btn.setToolTip("Delete the currently selected profile")
        self._del_prof_btn.clicked.connect(self._prompt_delete_profile)
        prof_bar.addWidget(self._del_prof_btn)
        prof_bar.addStretch(1)
        content_layout.addLayout(prof_bar)

        self._tabs = QTabWidget(content_wrap)
        self._tabs.addTab(self._build_home_tab(), "★ Home")
        self._tabs.addTab(self._build_gear_tab(), "My Gear")
        self._tabs.addTab(self._build_guides_tab(), "Build && Guides")
        self._tabs.addTab(self._build_hotkeys_tab(), "Hotkeys")
        self._tabs.addTab(self._build_settings_tab(), "Settings")
        self._tabs.addTab(self._build_logs_tab(), "Logs")
        self._tabs.addTab(self._build_guide_tab(), "Guide")
        content_layout.addWidget(self._tabs)
        root.addWidget(content_wrap, 1)

        # --- Footer Bar ---
        footer = QFrame(self._shell)
        footer.setObjectName("FooterBar")
        footer.setFixedHeight(46)
        f_layout = QHBoxLayout(footer)
        f_layout.setContentsMargins(16, 6, 16, 6)
        f_layout.setSpacing(12)

        sync_shortcut_btn = QPushButton("Import / Sync Build")
        sync_shortcut_btn.clicked.connect(self.focus_gear_tab)
        f_layout.addWidget(sync_shortcut_btn)

        hud_btn = QPushButton("Toggle Side HUD")
        hud_btn.clicked.connect(self.toggle_hud_requested.emit)
        f_layout.addWidget(hud_btn)

        f_layout.addStretch(1)

        op_lbl = QLabel("This window:   see-through")
        op_lbl.setObjectName("MutedText")
        f_layout.addWidget(op_lbl)

        self._opacity_slider = QSlider(Qt.Orientation.Horizontal)
        self._opacity_slider.setRange(45, 100)
        self._opacity_slider.setFixedWidth(130)
        self._opacity_slider.valueChanged.connect(self._on_opacity_changed)
        f_layout.addWidget(self._opacity_slider)

        solid_lbl = QLabel("solid")
        solid_lbl.setObjectName("MutedText")
        f_layout.addWidget(solid_lbl)

        size_grip = QSizeGrip(self)
        size_grip.setFixedSize(16, 16)
        size_grip.setToolTip("Drag to resize window")
        f_layout.addWidget(size_grip, 0, Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignRight)

        root.addWidget(footer)

    def focus_gear_tab(self) -> None:
        self._tabs.setCurrentIndex(1)
        self.show()
        self.raise_()
        self.activateWindow()

    # Tabs

    def _build_home_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 10, 0, 0)
        layout.setSpacing(12)

        top_row = QHBoxLayout()
        top_row.setSpacing(12)

        # Left Card: Character Summary
        char_card = QFrame()
        char_card.setObjectName("SectionCard")
        c_lay = QVBoxLayout(char_card)
        c_lay.setContentsMargins(14, 12, 14, 12)
        c_lay.setSpacing(6)

        c_title = QLabel("Your character")
        c_title.setObjectName("SectionTitle")
        c_lay.addWidget(c_title)

        self._char_line_1 = QLabel("✓ No build synced yet — open My Gear to import PoB2 / poe.ninja")
        self._char_line_2 = QLabel("✓ Gear: 0 slots saved")
        self._char_line_3 = QLabel("✓ Resistances: —")
        self._char_line_4 = QLabel("✓ Attribute margins: —")
        self._char_line_5 = QLabel("✓ Core skills: —")
        self._char_line_6 = QLabel()
        self._char_line_zone = QLabel("✓ Live zone (Client.txt): waiting for PoE 2...")
        for lbl in (
            self._char_line_1,
            self._char_line_2,
            self._char_line_3,
            self._char_line_4,
            self._char_line_5,
            self._char_line_6,
            self._char_line_zone,
        ):
            lbl.setWordWrap(True)
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            c_lay.addWidget(lbl)
        c_lay.addStretch(1)
        top_row.addWidget(char_card, 3)

        # Right Card: Quick Keys
        keys_card = QFrame()
        keys_card.setObjectName("SectionCard")
        k_lay = QVBoxLayout(keys_card)
        k_lay.setContentsMargins(14, 12, 14, 12)
        k_lay.setSpacing(7)

        k_title = QLabel("Quick keys")
        k_title.setObjectName("SectionTitle")
        k_lay.addWidget(k_title)

        self._qk_inspect = self._add_keycap_row(k_lay, "F5", "inspect hovered item")
        self._qk_equip = self._add_keycap_row(k_lay, "F6", "mark item as equipped")
        self._qk_toggle = self._add_keycap_row(k_lay, "F7", "show / hide this window")
        self._qk_sync = self._add_keycap_row(k_lay, "F8", "open build sync")
        self._qk_hud = self._add_keycap_row(k_lay, "F9", "toggle side HUD")

        hint = QLabel("Change any single key in the Hotkeys tab (zero Alt conflicts).")
        hint.setObjectName("MutedText")
        hint.setWordWrap(True)
        k_lay.addWidget(hint)
        k_lay.addStretch(1)
        top_row.addWidget(keys_card, 2)

        layout.addLayout(top_row)

        # Middle Card: Profile Readiness Checklist
        ready_card = QFrame()
        ready_card.setObjectName("SectionCard")
        r_lay = QVBoxLayout(ready_card)
        r_lay.setContentsMargins(14, 10, 14, 10)
        r_lay.setSpacing(4)

        r_title = QLabel("Profile Readiness")
        r_title.setObjectName("SectionTitle")
        r_title.setToolTip(
            "Real-time setup checklist for the active character profile. "
            "Use the quick buttons on the right to jump straight to each setting."
        )
        r_lay.addWidget(r_title)

        self._readiness_container = QWidget()
        self._readiness_layout = QVBoxLayout(self._readiness_container)
        self._readiness_layout.setContentsMargins(0, 0, 0, 0)
        self._readiness_layout.setSpacing(3)
        r_lay.addWidget(self._readiness_container)
        layout.addWidget(ready_card)

        # Bottom Card: Next Up / Upgrade Goals
        up_card = QFrame()
        up_card.setObjectName("SectionCard")
        u_lay = QVBoxLayout(up_card)
        u_lay.setContentsMargins(14, 12, 14, 12)
        u_lay.setSpacing(6)

        u_title = QLabel("Next up: what to upgrade")
        u_title.setObjectName("SectionTitle")
        u_lay.addWidget(u_title)

        self._upgrades_label = QLabel()
        self._upgrades_label.setWordWrap(True)
        self._upgrades_label.setTextFormat(Qt.TextFormat.RichText)
        self._upgrades_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self._upgrades_label.setText(
            f'<span style="color:{ACCENT_AMBER};">▲ Import your build in <b>My Gear</b> '
            "(or click Load Sample Duelist) to see live resistance gaps, gem attribute margins, and weakest slots.</span>"
        )
        u_lay.addWidget(self._upgrades_label)

        # Vendor / Stash Regex Search Bar (<= 50 chars)
        vr_title = QLabel("Vendor & Stash Regex (paste into PoE 2 vendor search, ≤50 chars)")
        vr_title.setObjectName("MutedText")
        u_lay.addWidget(vr_title)

        vr_row = QHBoxLayout()
        vr_row.setSpacing(6)
        self._vendor_preset_combo = QComboBox()
        for p_key, p_lbl in PRESET_LABELS:
            self._vendor_preset_combo.addItem(p_lbl, p_key)
        self._vendor_preset_combo.setFixedWidth(165)
        self._vendor_preset_combo.currentIndexChanged.connect(self._update_vendor_regex_preview)
        vr_row.addWidget(self._vendor_preset_combo)

        self._vendor_regex_edit = QLineEdit()
        self._vendor_regex_edit.setReadOnly(True)
        self._vendor_regex_edit.setStyleSheet("font-family: 'Cascadia Mono', 'Consolas', monospace;")
        vr_row.addWidget(self._vendor_regex_edit, 1)

        copy_vr_btn = QPushButton("Copy Regex")
        copy_vr_btn.clicked.connect(self._copy_vendor_regex)
        vr_row.addWidget(copy_vr_btn)

        self._vendor_copy_lbl = QLabel("")
        self._vendor_copy_lbl.setObjectName("MutedText")
        vr_row.addWidget(self._vendor_copy_lbl)
        u_lay.addLayout(vr_row)

        u_lay.addStretch(1)
        layout.addWidget(up_card, 1)

        return page

    def _add_keycap_row(self, parent_layout: QVBoxLayout, key_text: str, desc: str) -> QLabel:
        row = QHBoxLayout()
        row.setSpacing(8)
        cap = QLabel(key_text)
        cap.setObjectName("Keycap")
        cap.setFixedWidth(56)
        cap.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl = QLabel(desc)
        row.addWidget(cap)
        row.addWidget(lbl, 1)
        parent_layout.addLayout(row)
        return cap

    def _build_gear_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 10, 0, 0)
        layout.setSpacing(10)

        # Import Bar Card (compact single row)
        imp_card = QFrame()
        imp_card.setObjectName("SectionCard")
        i_lay = QVBoxLayout(imp_card)
        i_lay.setContentsMargins(14, 10, 14, 10)
        i_lay.setSpacing(6)

        top_sync_row = QHBoxLayout()
        top_sync_row.setSpacing(8)
        title = QLabel("Build Import (PoB2 / poe.ninja)")
        title.setObjectName("SectionTitle")
        top_sync_row.addWidget(title)

        self._gear_last_import_lbl = QLabel("Not imported yet")
        self._gear_last_import_lbl.setObjectName("MutedText")
        self._gear_last_import_lbl.setWordWrap(True)
        top_sync_row.addWidget(self._gear_last_import_lbl, 1)

        self._import_btn = QPushButton("Paste PoB Code")
        self._import_btn.setToolTip(
            "Import a PoB2 code directly from clipboard (opens paste dialog if clipboard is empty/invalid)"
        )
        self._import_btn.clicked.connect(self._start_build_import)
        top_sync_row.addWidget(self._import_btn)
        i_lay.addLayout(top_sync_row)

        url_row = QHBoxLayout()
        url_row.setSpacing(8)
        url_lbl = QLabel("poe.ninja:")
        url_lbl.setObjectName("MutedText")
        url_row.addWidget(url_lbl)

        self._gear_poeninja_url_input = QLineEdit()
        self._gear_poeninja_url_input.setPlaceholderText("https://poe.ninja/poe2/builds/...")
        self._gear_poeninja_url_input.textChanged.connect(
            lambda txt: self._on_poeninja_url_text_changed(txt, source="gear")
        )
        self._gear_poeninja_url_input.editingFinished.connect(
            lambda: self._on_poeninja_url_editing_finished(source="gear")
        )
        url_row.addWidget(self._gear_poeninja_url_input, 1)

        self._gear_open_poeninja_btn = QPushButton("Open Link")
        self._gear_open_poeninja_btn.setEnabled(False)
        self._gear_open_poeninja_btn.setToolTip(
            "Open your character page on poe.ninja to copy the PoB2 code"
        )
        self._gear_open_poeninja_btn.clicked.connect(
            lambda: self._on_open_poeninja_url_clicked(source="gear")
        )
        url_row.addWidget(self._gear_open_poeninja_btn)
        i_lay.addLayout(url_row)

        self._import_status = QLabel(
            "On poe.ninja, click 'Copy Path of Building code to clipboard', then click Paste PoB Code."
        )
        self._import_status.setObjectName("MutedText")
        self._import_status.setWordWrap(True)
        i_lay.addWidget(self._import_status)

        layout.addWidget(imp_card)

        # Equipped Gear Table (with per-row Remove button)
        self._gear_table = QTableWidget(len(CANONICAL_SLOTS), 6)
        self._gear_table.setHorizontalHeaderLabels(
            ["Slot", "Equipped Item", "iLvl", "Key Stats", "Score", ""]
        )
        self._gear_table.verticalHeader().setVisible(False)
        self._gear_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._gear_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._gear_table.setAlternatingRowColors(True)
        self._gear_table.setStyleSheet(
            f"QTableWidget {{ background-color: #1D1814; alternate-background-color: #231D18; "
            f"color: {TEXT_BODY}; gridline-color: #362B1F; border: 1px solid #3D3123; font-size: 11.5px; }}"
            f"QHeaderView::section {{ background-color: #261F18; color: {TEXT_GOLD}; "
            f"border: 1px solid #3D3123; padding: 5px; font-family: 'Georgia', serif; font-size: 11.5px; }}"
            f"QTableWidget::item:selected {{ background-color: #382C20; color: {TEXT_GOLD}; }}"
        )
        hdr = self._gear_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self._gear_table.setColumnWidth(0, 105)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self._gear_table.setColumnWidth(5, 76)

        layout.addWidget(self._gear_table, 1)
        return page

    def _make_kpi_card(
        self, title: str, initial_value: str, accent_color: str, initial_sub: str = ""
    ) -> tuple[QFrame, QLabel, QLabel]:
        card = QFrame()
        card.setStyleSheet(
            "QFrame { background-color: #1A1511; border: 1px solid #3D3123; border-radius: 4px; }"
        )
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(14, 10, 14, 10)
        c_lay.setSpacing(3)

        t_lbl = QLabel(title)
        t_lbl.setStyleSheet("color: #988974; font-size: 10.5px; font-weight: 600; border: none;")
        c_lay.addWidget(t_lbl)

        v_lbl = QLabel(initial_value)
        v_lbl.setStyleSheet(
            f"color: {accent_color}; font-family: 'Georgia', serif; font-size: 20px; font-weight: 700; border: none;"
        )
        c_lay.addWidget(v_lbl)

        s_lbl = QLabel(initial_sub)
        s_lbl.setStyleSheet("color: #B9AC98; font-size: 10px; border: none;")
        s_lbl.setWordWrap(True)
        c_lay.addWidget(s_lbl)
        return card, v_lbl, s_lbl

    def _build_guides_tab(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)
        root.setContentsMargins(0, 8, 0, 0)
        root.setSpacing(8)

        self._guides_subtabs = QTabWidget(page)
        self._guides_subtabs.setStyleSheet(
            "QTabWidget::pane { border: 1px solid #3D3123; border-radius: 3px; background: #14110E; }"
            "QTabBar::tab { background: #1E1813; color: #B9AC98; border: 1px solid #3D3123; "
            "padding: 6px 14px; margin-right: 4px; border-top-left-radius: 3px; border-top-right-radius: 3px; }"
            f"QTabBar::tab:selected {{ background: #2A2118; color: {TEXT_GOLD}; border-bottom-color: #2A2118; font-weight: 700; }}"
            "QTabBar::tab:hover { color: #E5CCA0; }"
        )

        # Keep hidden archetype line edit for compatibility with existing signal
        self._archetype_edit = QLineEdit()
        self._archetype_edit.hide()

        # Sub-tab 1: Overview
        ov_page = QWidget()
        ov_lay = QVBoxLayout(ov_page)
        ov_lay.setContentsMargins(14, 14, 14, 14)
        ov_lay.setSpacing(12)

        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(10)

        c_pts, self._kpi_passive_val, self._kpi_passive_sub = self._make_kpi_card(
            "PASSIVE POINTS ALLOCATED", "0", TEXT_GOLD, "Tree version: —"
        )
        c_mat, self._kpi_matched_val, self._kpi_matched_sub = self._make_kpi_card(
            "MATCHED NODES", "0", ACCENT_GREEN, "Aligned with target"
        )
        c_add, self._kpi_add_val, self._kpi_add_sub = self._make_kpi_card(
            "TO ADD", "0", "#78C86A", "0 KS · 0 Not · 0 min"
        )
        c_rem, self._kpi_rem_val, self._kpi_rem_sub = self._make_kpi_card(
            "TO REMOVE", "0", ACCENT_AMBER, "0 KS · 0 Not · 0 min"
        )
        for card in (c_pts, c_mat, c_add, c_rem):
            kpi_row.addWidget(card, 1)
        ov_lay.addLayout(kpi_row)

        # Quick tree meta + Sync Tree DB row
        meta_card = QFrame()
        meta_card.setObjectName("SectionCard")
        m_lay = QHBoxLayout(meta_card)
        m_lay.setContentsMargins(14, 10, 14, 10)
        m_lay.setSpacing(10)

        meta_left = QVBoxLayout()
        meta_left.setSpacing(2)
        self._passive_points_lbl = QLabel("0 Passive Points")
        self._passive_points_lbl.setStyleSheet(
            f"font-family: 'Georgia', serif; font-size: 13px; font-weight: 700; color: {TEXT_GOLD};"
        )
        meta_left.addWidget(self._passive_points_lbl)
        self._passive_meta = QLabel("Tree version: —  •  Snapshot hash: —")
        self._passive_meta.setObjectName("MutedText")
        meta_left.addWidget(self._passive_meta)
        m_lay.addLayout(meta_left, 1)

        self._tree_db_btn = QPushButton("Sync Tree DB")
        self._tree_db_btn.setToolTip(
            "Download latest official Path of Building 2 passive tree notables from GitHub"
        )
        self._tree_db_btn.clicked.connect(self._start_tree_db_sync)
        m_lay.addWidget(self._tree_db_btn)
        ov_lay.addWidget(meta_card)

        # Quick Build Import (PoB2 / poe.ninja) card
        bi_ov_card = QFrame()
        bi_ov_card.setObjectName("SectionCard")
        bi_ov_outer = QVBoxLayout(bi_ov_card)
        bi_ov_outer.setContentsMargins(14, 12, 14, 12)
        bi_ov_outer.setSpacing(6)

        bi_ov_lay = QHBoxLayout()
        bi_ov_lay.setSpacing(10)

        bi_ov_left = QVBoxLayout()
        bi_ov_left.setSpacing(3)
        bi_ov_title = QLabel("Build Import (PoB2 / poe.ninja)")
        bi_ov_title.setObjectName("SectionTitle")
        bi_ov_left.addWidget(bi_ov_title)
        self._overview_import_status = QLabel(
            "On poe.ninja, click 'Copy Path of Building code to clipboard', then click Paste PoB Code."
        )
        self._overview_import_status.setObjectName("MutedText")
        self._overview_import_status.setWordWrap(True)
        bi_ov_left.addWidget(self._overview_import_status)
        bi_ov_lay.addLayout(bi_ov_left, 1)

        self._overview_paste_btn = QPushButton("Paste PoB Code")
        self._overview_paste_btn.setToolTip(
            "Import a PoB2 code directly from clipboard (opens paste dialog if clipboard is empty/invalid)"
        )
        self._overview_paste_btn.clicked.connect(self._start_build_import)
        bi_ov_lay.addWidget(self._overview_paste_btn)
        bi_ov_outer.addLayout(bi_ov_lay)

        ov_url_row = QHBoxLayout()
        ov_url_row.setSpacing(8)
        ov_url_lbl = QLabel("poe.ninja:")
        ov_url_lbl.setObjectName("MutedText")
        ov_url_row.addWidget(ov_url_lbl)

        self._overview_poeninja_url_input = QLineEdit()
        self._overview_poeninja_url_input.setPlaceholderText("https://poe.ninja/poe2/builds/...")
        self._overview_poeninja_url_input.textChanged.connect(
            lambda txt: self._on_poeninja_url_text_changed(txt, source="overview")
        )
        self._overview_poeninja_url_input.editingFinished.connect(
            lambda: self._on_poeninja_url_editing_finished(source="overview")
        )
        ov_url_row.addWidget(self._overview_poeninja_url_input, 1)

        self._overview_open_poeninja_btn = QPushButton("Open Link")
        self._overview_open_poeninja_btn.setEnabled(False)
        self._overview_open_poeninja_btn.setToolTip(
            "Open your character page on poe.ninja to copy the PoB2 code"
        )
        self._overview_open_poeninja_btn.clicked.connect(
            lambda: self._on_open_poeninja_url_clicked(source="overview")
        )
        ov_url_row.addWidget(self._overview_open_poeninja_btn)
        bi_ov_outer.addLayout(ov_url_row)
        ov_lay.addWidget(bi_ov_card)

        ov_lay.addStretch(1)
        self._guides_subtabs.addTab(ov_page, "Overview")

        # Sub-tab 2: Skills
        sk_page = QWidget()
        sk_lay = QVBoxLayout(sk_page)
        sk_lay.setContentsMargins(14, 14, 14, 14)
        sk_lay.setSpacing(10)

        sk_card = QFrame()
        sk_card.setObjectName("SectionCard")
        sc_lay = QVBoxLayout(sk_card)
        sc_lay.setContentsMargins(14, 12, 14, 12)
        sc_lay.setSpacing(10)

        sk_hdr_row = QHBoxLayout()
        sk_hdr_row.setSpacing(8)
        sk_lbl = QLabel("Core Skills (check what you play):")
        sk_lbl.setObjectName("SectionTitle")
        sk_hdr_row.addWidget(sk_lbl, 1)

        self._class_skill_combo = QComboBox()
        self._class_skill_combo.addItems(list(self._class_skills_catalog.keys()) or ["Duelist"])
        self._class_skill_combo.setFixedWidth(135)
        sk_hdr_row.addWidget(self._class_skill_combo)

        load_cls_btn = QPushButton("+ Load Class Skills")
        load_cls_btn.setToolTip("Load main PoE 2 skills for the selected class (unchecked by default)")
        load_cls_btn.clicked.connect(self._load_selected_class_skills)
        sk_hdr_row.addWidget(load_cls_btn)
        sc_lay.addLayout(sk_hdr_row)

        add_sk_row = QHBoxLayout()
        add_sk_row.setSpacing(8)
        self._add_skill_edit = QLineEdit()
        self._add_skill_edit.setPlaceholderText("Add custom skill (e.g. Charged Slash)...")
        self._add_skill_edit.returnPressed.connect(self._add_custom_skill)
        add_sk_row.addWidget(self._add_skill_edit, 1)

        add_sk_btn = QPushButton("+ Add")
        add_sk_btn.clicked.connect(self._add_custom_skill)
        add_sk_row.addWidget(add_sk_btn)

        save_sk_btn = QPushButton("Save Skills")
        save_sk_btn.setStyleSheet(
            "QPushButton { background-color: #263322; color: #A6E89A; border: 1px solid #4B7A43; padding: 4px 12px; }"
            "QPushButton:hover { background-color: #32452D; border-color: #78C86A; }"
        )
        save_sk_btn.clicked.connect(self._save_build_focus)
        add_sk_row.addWidget(save_sk_btn)
        sc_lay.addLayout(add_sk_row)

        self._skills_list = QListWidget()
        self._skills_list.setMinimumHeight(240)
        self._skills_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._skills_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._skills_list.setStyleSheet(
            f"QListWidget {{ background-color: #181410; color: {TEXT_BODY}; "
            f"border: 1px solid #3D3123; border-radius: 3px; padding: 6px; }}"
        )
        sc_lay.addWidget(self._skills_list, 1)

        self._skills_saved_lbl = QLabel("Saved skills: none yet")
        self._skills_saved_lbl.setObjectName("MutedText")
        self._skills_saved_lbl.setWordWrap(True)
        sc_lay.addWidget(self._skills_saved_lbl)

        sk_lay.addWidget(sk_card, 1)
        self._guides_subtabs.addTab(sk_page, "Skills")

        # Sub-tab 3: Guides & AI
        ga_page = QWidget()
        ga_lay = QHBoxLayout(ga_page)
        ga_lay.setContentsMargins(14, 14, 14, 14)
        ga_lay.setSpacing(12)

        # Left column: Reference Build Guides
        left_card = QFrame()
        left_card.setObjectName("SectionCard")
        l_lay = QVBoxLayout(left_card)
        l_lay.setContentsMargins(14, 12, 14, 12)
        l_lay.setSpacing(10)

        ref_lbl = QLabel("Reference Build Guides (Mobalytics / Maxroll / PoE 2)")
        ref_lbl.setObjectName("SectionTitle")
        l_lay.addWidget(ref_lbl)

        url_row = QHBoxLayout()
        url_row.setSpacing(6)
        self._ref_url_edit = QLineEdit()
        self._ref_url_edit.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._ref_url_edit.setPlaceholderText("Paste build guide URL (e.g. mobalytics.gg/poe-2/builds/...)")
        self._ref_url_edit.returnPressed.connect(self._add_ref_url)
        url_row.addWidget(self._ref_url_edit, 1)

        add_url_btn = QPushButton("+ URL")
        add_url_btn.clicked.connect(self._add_ref_url)
        url_row.addWidget(add_url_btn)

        self._search_btn = QPushButton("Search Similar")
        self._search_btn.setToolTip("Search online for similar PoE 2 builds using your core skills")
        self._search_btn.clicked.connect(self._start_build_search)
        url_row.addWidget(self._search_btn)
        l_lay.addLayout(url_row)

        guides_scroll = QScrollArea()
        guides_scroll.setWidgetResizable(True)
        guides_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        guides_scroll.setFrameShape(QFrame.Shape.NoFrame)
        guides_scroll.setStyleSheet("QScrollArea { background: transparent; }")

        guides_inner = QWidget()
        gi_lay = QVBoxLayout(guides_inner)
        gi_lay.setContentsMargins(0, 0, 0, 0)
        gi_lay.setSpacing(8)

        self._refs_container = QWidget()
        self._refs_layout = QVBoxLayout(self._refs_container)
        self._refs_layout.setContentsMargins(0, 2, 0, 2)
        self._refs_layout.setSpacing(6)
        gi_lay.addWidget(self._refs_container)

        self._search_status = QLabel("")
        self._search_status.setObjectName("MutedText")
        self._search_status.setWordWrap(True)
        gi_lay.addWidget(self._search_status)

        self._search_results_container = QWidget()
        self._search_results_layout = QVBoxLayout(self._search_results_container)
        self._search_results_layout.setContentsMargins(0, 0, 0, 0)
        self._search_results_layout.setSpacing(6)
        gi_lay.addWidget(self._search_results_container)
        gi_lay.addStretch(1)

        guides_scroll.setWidget(guides_inner)
        l_lay.addWidget(guides_scroll, 1)
        ga_lay.addWidget(left_card, 1)

        # Right column: AI Build Blueprint
        right_card = QFrame()
        right_card.setObjectName("SectionCard")
        r_lay = QVBoxLayout(right_card)
        r_lay.setContentsMargins(14, 12, 14, 12)
        r_lay.setSpacing(8)

        bp_hdr = QHBoxLayout()
        bp_hdr.setSpacing(8)
        bp_title = QLabel("AI Build Blueprint")
        bp_title.setObjectName("SectionTitle")
        bp_hdr.addWidget(bp_title, 1)

        mode_lbl = QLabel("Mode:")
        mode_lbl.setObjectName("MutedText")
        bp_hdr.addWidget(mode_lbl)

        self._mode_combo = QComboBox()
        self._mode_combo.addItem("Flexible (1–3 Guides)", "flexible")
        self._mode_combo.addItem("Strict (1 Guide)", "strict")
        self._mode_combo.currentIndexChanged.connect(self._on_guidance_mode_changed)
        bp_hdr.addWidget(self._mode_combo)

        self._synth_btn = QPushButton("Synthesize Build Plan")
        self._synth_btn.setStyleSheet(
            "QPushButton { background-color: #2B3A24; color: #B4F0A7; "
            "border: 1px solid #5EA852; border-radius: 3px; padding: 5px 12px; "
            "font-family: 'Georgia', serif; font-size: 11.5px; font-weight: 700; }"
            "QPushButton:hover { background-color: #364C2D; border-color: #8CE69B; }"
        )
        self._synth_btn.clicked.connect(self._start_blueprint_synthesis)
        bp_hdr.addWidget(self._synth_btn)
        r_lay.addLayout(bp_hdr)

        self._synth_status = QLabel(
            "Add 1 guide (Strict) or 1–3 guides (Flexible), then click Synthesize Build Plan."
        )
        self._synth_status.setObjectName("MutedText")
        self._synth_status.setWordWrap(True)
        r_lay.addWidget(self._synth_status)

        self._traits_box = QFrame()
        self._traits_box.setStyleSheet(
            "QFrame { background-color: #1A1612; border: 1px solid #3D3123; border-radius: 3px; }"
        )
        tb_lay = QVBoxLayout(self._traits_box)
        tb_lay.setContentsMargins(10, 8, 10, 8)
        tb_lay.setSpacing(6)

        w_row = QHBoxLayout()
        w_row.setSpacing(6)
        w_lbl = QLabel("Weapon:")
        w_lbl.setObjectName("MutedText")
        w_row.addWidget(w_lbl)

        self._weapon_style_combo = QComboBox()
        self._weapon_style_combo.addItems(WEAPON_STYLE_OPTIONS)
        w_row.addWidget(self._weapon_style_combo, 1)

        self._readapt_btn = QPushButton("Re-Adapt Plan")
        self._readapt_btn.setToolTip(
            "Regenerate the Build Blueprint obeying your chosen Weapon Style and checked traits"
        )
        self._readapt_btn.setStyleSheet(
            "QPushButton { background-color: #36291A; color: #F5D27A; border: 1px solid #9E7E4E; "
            "padding: 3px 10px; font-family: 'Georgia', serif; font-size: 11px; font-weight: 700; }"
            "QPushButton:hover { background-color: #4A3823; border-color: #E5CCA0; }"
        )
        self._readapt_btn.clicked.connect(lambda: self._start_blueprint_synthesis(use_custom_traits=True))
        w_row.addWidget(self._readapt_btn)
        tb_lay.addLayout(w_row)

        tr_hint = QLabel("Build Traits (uncheck anything you want to exclude, then click Re-Adapt Plan):")
        tr_hint.setObjectName("MutedText")
        tr_hint.setWordWrap(True)
        tb_lay.addWidget(tr_hint)

        self._traits_grid_widget = QWidget()
        self._traits_grid = QGridLayout(self._traits_grid_widget)
        self._traits_grid.setContentsMargins(0, 0, 0, 0)
        self._traits_grid.setHorizontalSpacing(10)
        self._traits_grid.setVerticalSpacing(4)
        tb_lay.addWidget(self._traits_grid_widget)

        self._traits_box.hide()
        r_lay.addWidget(self._traits_box)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; }")

        self._blueprint_view = QLabel()
        self._blueprint_view.setWordWrap(True)
        self._blueprint_view.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self._blueprint_view.setTextFormat(Qt.TextFormat.RichText)
        self._blueprint_view.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self._blueprint_view.setStyleSheet(
            "background-color: #181410; border: 1px solid #3D3123; border-radius: 3px; "
            "padding: 12px; font-size: 11.5px; line-height: 1.45;"
        )
        self._blueprint_view.setText(
            '<span style="color:#988974;">No Build Blueprint synthesized yet.<br/><br/>'
            "Once synthesized, your <b>Passive Tree Priorities</b>, <b>Target Affixes per Slot</b>, "
            "and <b>Key Uniques</b> will appear here and automatically guide both <b>F5</b> item checks "
            "and the <b>To Upgrade</b> section in your Side HUD (F9).</span>"
        )
        scroll.setWidget(self._blueprint_view)
        r_lay.addWidget(scroll, 1)
        ga_lay.addWidget(right_card, 1)

        self._guides_subtabs.addTab(ga_page, "Guides && AI")

        # Sub-tab 4: Tree Roadmap
        tr_page = QWidget()
        tr_outer = QVBoxLayout(tr_page)
        tr_outer.setContentsMargins(14, 14, 14, 14)
        tr_outer.setSpacing(12)

        tr_scroll = QScrollArea()
        tr_scroll.setWidgetResizable(True)
        tr_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        tr_scroll.setFrameShape(QFrame.Shape.NoFrame)
        tr_scroll.setStyleSheet("QScrollArea { background: transparent; }")

        tr_inner = QWidget()
        ti_lay = QVBoxLayout(tr_inner)
        ti_lay.setContentsMargins(0, 0, 0, 0)
        ti_lay.setSpacing(12)

        # Build Progression (Passive Tree Diff) — full width
        prog_box = QFrame()
        prog_box.setObjectName("SectionCard")
        p_lay = QVBoxLayout(prog_box)
        p_lay.setContentsMargins(14, 12, 14, 12)
        p_lay.setSpacing(8)

        p_hdr = QHBoxLayout()
        p_title = QLabel("Build Progression (Passive Tree Diff) (i)")
        p_title.setStyleSheet(f"color: {TEXT_GOLD}; font-weight: 700; font-size: 13px; border: none;")
        p_title.setToolTip(
            "Compares your currently allocated passive nodes against your Target Build.\n"
            "• To Add: prioritized missing nodes (Keystones/Notables/minors).\n"
            "• To Remove: allocated nodes absent from target (respec candidates).\n"
            "• Optional: temporary/transitional nodes to keep until gear improves.\n"
            "Click 'Generate AI Roadmap' to get a prioritized plan from Gemini."
        )
        p_hdr.addWidget(p_title, 1)

        self._roadmap_btn = QPushButton("Generate AI Roadmap")
        self._roadmap_btn.setToolTip(
            "Ask Gemini for prioritized TO ADD / TO REMOVE / OPTIONAL passive steps from your real diff"
        )
        self._roadmap_btn.setStyleSheet("padding: 4px 12px; font-size: 11px; font-weight: 700;")
        self._roadmap_btn.clicked.connect(self._start_progression_roadmap)
        p_hdr.addWidget(self._roadmap_btn)
        p_lay.addLayout(p_hdr)

        self._prog_diff_lbl = QLabel(
            "Sync poe.ninja or import a target build to compare allocated passive nodes."
        )
        self._prog_diff_lbl.setWordWrap(True)
        self._prog_diff_lbl.setTextFormat(Qt.TextFormat.RichText)
        self._prog_diff_lbl.setStyleSheet("color: #B9AC98; font-size: 11.5px; border: none;")
        p_lay.addWidget(self._prog_diff_lbl)

        self._prog_roadmap_lbl = QLabel("")
        self._prog_roadmap_lbl.setWordWrap(True)
        self._prog_roadmap_lbl.setTextFormat(Qt.TextFormat.RichText)
        self._prog_roadmap_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._prog_roadmap_lbl.setStyleSheet(
            "background-color: #181410; border: 1px solid #3D3123; border-radius: 3px; "
            "padding: 10px; font-size: 11.5px;"
        )
        self._prog_roadmap_lbl.hide()
        p_lay.addWidget(self._prog_roadmap_lbl)
        ti_lay.addWidget(prog_box)

        # Local Passive Tree — full width
        lt_box = QFrame()
        lt_box.setObjectName("SectionCard")
        lt_lay = QVBoxLayout(lt_box)
        lt_lay.setContentsMargins(14, 12, 14, 12)
        lt_lay.setSpacing(8)

        lt_title = QLabel("Local Passive Tree")
        lt_title.setStyleSheet(f"color: {TEXT_GOLD}; font-weight: 700; font-size: 13px; border: none;")
        lt_title.setToolTip(
            "Imported from poe.ninja / Path of Building 2. You can also add node names or IDs manually."
        )
        lt_lay.addWidget(lt_title)

        self._tree_ver_counter_lbl = QLabel("Allocated: 0 nodes")
        self._tree_ver_counter_lbl.setStyleSheet("color: #B9AC98; font-size: 11px; border: none;")
        lt_lay.addWidget(self._tree_ver_counter_lbl)

        lt_add_row = QHBoxLayout()
        lt_add_row.setSpacing(8)
        self._add_node_edit = QLineEdit()
        self._add_node_edit.setPlaceholderText("Add node name or ID...")
        self._add_node_edit.returnPressed.connect(self._on_add_local_node_clicked)
        lt_add_row.addWidget(self._add_node_edit, 1)

        add_node_btn = QPushButton("+ Add Node")
        add_node_btn.setStyleSheet("padding: 4px 12px; font-size: 11px;")
        add_node_btn.clicked.connect(self._on_add_local_node_clicked)
        lt_add_row.addWidget(add_node_btn)
        lt_lay.addLayout(lt_add_row)

        self._tree_ver_list_lbl = QLabel("")
        self._tree_ver_list_lbl.setWordWrap(True)
        self._tree_ver_list_lbl.setTextFormat(Qt.TextFormat.RichText)
        self._tree_ver_list_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._tree_ver_list_lbl.setStyleSheet("font-size: 11px; border: none;")
        lt_lay.addWidget(self._tree_ver_list_lbl)
        ti_lay.addWidget(lt_box)
        ti_lay.addStretch(1)

        tr_scroll.setWidget(tr_inner)
        tr_outer.addWidget(tr_scroll, 1)
        self._guides_subtabs.addTab(tr_page, "Tree Roadmap")

        # Sub-tab 5: Quests (Act 1 – Act 5)
        q_page = QWidget()
        q_outer = QVBoxLayout(q_page)
        q_outer.setContentsMargins(14, 14, 14, 14)
        q_outer.setSpacing(10)

        q_scroll = QScrollArea()
        q_scroll.setWidgetResizable(True)
        q_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        q_scroll.setFrameShape(QFrame.Shape.NoFrame)
        q_scroll.setStyleSheet("QScrollArea { background: transparent; }")

        q_inner = QWidget()
        qi_lay = QVBoxLayout(q_inner)
        qi_lay.setContentsMargins(0, 0, 0, 0)
        qi_lay.setSpacing(10)

        by_act: dict[int, list] = {}
        for entry in POE2_QUEST_REWARDS:
            by_act.setdefault(entry.act, []).append(entry)

        for act_num in sorted(by_act.keys()):
            act_box = QFrame()
            act_box.setObjectName("SectionCard")
            a_lay = QVBoxLayout(act_box)
            a_lay.setContentsMargins(12, 10, 12, 10)
            a_lay.setSpacing(6)

            a_title = QLabel(f"Act {act_num}")
            a_title.setStyleSheet(f"color: {TEXT_GOLD}; font-weight: 700; font-size: 12.5px; border: none;")
            a_lay.addWidget(a_title)

            for q in by_act[act_num]:
                row = QHBoxLayout()
                row.setSpacing(10)
                cb = QCheckBox(f"{q.quest_name} [{q.reward_id}]")
                cb.setChecked(True)
                cb.setFixedWidth(300)
                cb.setStyleSheet("border: none; font-size: 11px;")
                cb.stateChanged.connect(self._update_quests_summary_live)
                row.addWidget(cb)

                combo: QComboBox | None = None
                if q.is_choice:
                    combo = QComboBox()
                    combo.setFixedWidth(290)
                    for ch_name, ch_stats in q.choices.items():
                        display = f"{ch_name} — {' · '.join(ch_stats)}"
                        combo.addItem(display, ch_name)
                    def_idx = combo.findData(q.default_choice)
                    if def_idx >= 0:
                        combo.setCurrentIndex(def_idx)
                    combo.currentIndexChanged.connect(self._update_quests_summary_live)
                    row.addWidget(combo)
                else:
                    spacer = QWidget()
                    spacer.setFixedWidth(290)
                    row.addWidget(spacer)

                stats_lbl = QLabel(" · ".join(q.stats_for_choice(q.default_choice)))
                stats_lbl.setWordWrap(True)
                stats_lbl.setStyleSheet("color: #78C86A; font-size: 10.5px; border: none;")
                row.addWidget(stats_lbl, 1)
                a_lay.addLayout(row)
                self._quest_widgets[q.reward_id] = (cb, combo, stats_lbl, q)

            qi_lay.addWidget(act_box)

        qi_lay.addStretch(1)
        q_scroll.setWidget(q_inner)
        q_outer.addWidget(q_scroll, 1)

        q_foot = QFrame()
        q_foot.setObjectName("SectionCard")
        qf_lay = QHBoxLayout(q_foot)
        qf_lay.setContentsMargins(12, 8, 12, 8)
        qf_lay.setSpacing(10)

        self._quests_summary_lbl = QLabel(
            format_quest_totals_summary(compute_quest_reward_totals())
        )
        self._quests_summary_lbl.setWordWrap(True)
        self._quests_summary_lbl.setStyleSheet("color: #E5CCA0; font-size: 11px; border: none;")
        qf_lay.addWidget(self._quests_summary_lbl, 1)

        self._save_quests_btn = QPushButton("Save Quests")
        self._save_quests_btn.setStyleSheet(
            "QPushButton { background-color: #263322; color: #A6E89A; border: 1px solid #4B7A43; padding: 5px 14px; font-weight: 700; }"
            "QPushButton:hover { background-color: #32452D; border-color: #78C86A; }"
        )
        self._save_quests_btn.clicked.connect(self._on_save_quests_clicked)
        qf_lay.addWidget(self._save_quests_btn)
        self._quests_save_reset_timer = QTimer(self)
        self._quests_save_reset_timer.setSingleShot(True)
        self._quests_save_reset_timer.timeout.connect(self._reset_save_quests_btn)
        q_outer.addWidget(q_foot)

        self._guides_subtabs.addTab(q_page, "Quests")

        root.addWidget(self._guides_subtabs, 1)
        return page

    def _selected_guidance_mode(self) -> GuidanceMode:
        return self._mode_combo.currentData() or "flexible"

    def _on_guidance_mode_changed(self) -> None:
        mode = self._selected_guidance_mode()
        max_refs = MAX_REFS_BY_MODE[mode]
        if len(self._ref_builds) > max_refs:
            self._ref_builds = self._ref_builds[:max_refs]
            self._render_reference_builds()
            self._synth_status.setStyleSheet(f"color: {ACCENT_AMBER};")
            self._synth_status.setText(
                "Strict mode uses 1 build — kept the first reference guide."
            )

    def _get_checked_skills(self) -> list[str]:
        return [name for name, cb in self._skill_checkboxes.items() if cb.isChecked()]

    def _add_skill_row(self, skill_name: str, checked: bool = True) -> None:
        key_low = skill_name.strip().lower()
        for existing_name, cb in self._skill_checkboxes.items():
            if existing_name.lower() == key_low:
                if checked:
                    cb.setChecked(True)
                return

        clean_name = skill_name.strip()
        row_widget = QWidget()
        row_lay = QHBoxLayout(row_widget)
        row_lay.setContentsMargins(6, 2, 6, 2)
        row_lay.setSpacing(6)

        cb = QCheckBox(clean_name)
        cb.setChecked(checked)
        row_lay.addWidget(cb, 1)

        rm_btn = QPushButton("✕")
        rm_btn.setFixedSize(22, 20)
        rm_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        rm_btn.setToolTip(f"Remove '{clean_name}'")
        rm_btn.setStyleSheet(
            "QPushButton { background-color: transparent; color: #988974; border: none; font-size: 11px; padding: 0px; }"
            "QPushButton:hover { background-color: #542722; color: #FFFFFF; border-radius: 2px; }"
        )
        row_lay.addWidget(rm_btn)

        list_item = QListWidgetItem(self._skills_list)
        list_item.setSizeHint(row_widget.sizeHint())
        self._skills_list.addItem(list_item)
        self._skills_list.setItemWidget(list_item, row_widget)
        self._skill_checkboxes[clean_name] = cb

        rm_btn.clicked.connect(
            lambda _c=False, n=clean_name, it=list_item: self._remove_skill_row(n, it)
        )

    def _remove_skill_row(self, skill_name: str, list_item: QListWidgetItem) -> None:
        self._skill_checkboxes.pop(skill_name, None)
        row = self._skills_list.row(list_item)
        if row >= 0:
            self._skills_list.takeItem(row)
        self._skills_saved_lbl.setStyleSheet(f"color: {ACCENT_AMBER};")
        self._skills_saved_lbl.setText(
            f"Removed '{skill_name}' from list — click Save Skills to persist."
        )

    def _load_selected_class_skills(self) -> None:
        cls_name = self._class_skill_combo.currentText()
        skills = self._class_skills_catalog.get(cls_name, [])
        added = 0
        for sk in skills:
            if not any(k.lower() == sk.lower() for k in self._skill_checkboxes):
                self._add_skill_row(sk, checked=False)
                added += 1
        self._skills_saved_lbl.setStyleSheet(f"color: {ACCENT_AMBER};")
        self._skills_saved_lbl.setText(
            f"Loaded {added} {cls_name} skills (unchecked) — check the ones you use, then click Save Skills."
        )

    def _add_custom_skill(self) -> None:
        name = self._add_skill_edit.text().strip()
        if not name:
            return
        self._add_skill_edit.clear()
        self._add_skill_row(name, checked=True)
        self._skills_saved_lbl.setStyleSheet(f"color: {ACCENT_AMBER};")
        self._skills_saved_lbl.setText(
            f"Added '{name}' — click Save Skills to save it to this profile."
        )

    def _save_build_focus(self) -> None:
        selected_skills = self._get_checked_skills()
        archetype = self._archetype_edit.text().strip()
        self.build_focus_updated.emit(archetype, selected_skills)
        prof_name = self._profile_combo.currentText() or "default"
        sk_preview = ", ".join(selected_skills) if selected_skills else "none"
        self._skills_saved_lbl.setStyleSheet(f"color: {ACCENT_GREEN};")
        self._skills_saved_lbl.setText(
            f"✓ Saved on profile '{prof_name}': {sk_preview}"
        )

    def _add_ref_url(self) -> None:
        raw = self._ref_url_edit.text().strip()
        if not raw:
            return
        try:
            ref = url_to_reference_build(raw)
        except ValueError as exc:
            self._synth_status.setStyleSheet(f"color: {ACCENT_RED};")
            self._synth_status.setText(f"⚠ {exc}")
            return
        self._ref_url_edit.clear()
        self._append_reference_build(ref)

    def _append_reference_build(self, ref: ReferenceBuild) -> None:
        mode = self._selected_guidance_mode()
        max_refs = MAX_REFS_BY_MODE[mode]
        if any(r.url.lower() == ref.url.lower() for r in self._ref_builds):
            return
        if len(self._ref_builds) >= max_refs:
            if mode == "strict":
                self._ref_builds = [ref]
            else:
                self._synth_status.setStyleSheet(f"color: {ACCENT_AMBER};")
                self._synth_status.setText(
                    f"⚠ Flexible mode allows up to {max_refs} reference guides. Remove one first."
                )
                return
        else:
            self._ref_builds.append(ref)
        self._render_reference_builds()

    def _remove_reference_build(self, url: str) -> None:
        self._ref_builds = [r for r in self._ref_builds if r.url != url]
        self._render_reference_builds()

    @staticmethod
    def _clear_layout(lay: QVBoxLayout) -> None:
        while lay.count():
            child = lay.takeAt(0)
            if child is not None:
                widget = child.widget()
                if widget is not None:
                    widget.deleteLater()

    def _render_reference_builds(self) -> None:
        self._clear_layout(self._refs_layout)
        if not self._ref_builds:
            empty = QLabel("No reference guides added yet.")
            empty.setObjectName("MutedText")
            self._refs_layout.addWidget(empty)
            return

        for ref in self._ref_builds:
            row_frame = QFrame()
            row_frame.setStyleSheet(
                "QFrame { background-color: #1A1612; border: 1px solid #3D3123; border-radius: 3px; }"
            )
            rl = QHBoxLayout(row_frame)
            rl.setContentsMargins(8, 4, 6, 4)
            rl.setSpacing(6)

            lbl = QLabel(f"<b>{ref.title}</b> <span style='color:#988974;'>({ref.source})</span>")
            lbl.setTextFormat(Qt.TextFormat.RichText)
            lbl.setWordWrap(True)
            rl.addWidget(lbl, 1)

            open_btn = QPushButton("Open Link ↗")
            open_btn.setStyleSheet("padding: 2px 7px; font-size: 10.5px;")
            open_btn.clicked.connect(
                lambda _c=False, u=ref.url: QDesktopServices.openUrl(QUrl(u))
            )
            rl.addWidget(open_btn)

            rm_btn = QPushButton("✕")
            rm_btn.setStyleSheet(
                "padding: 2px 6px; font-size: 10.5px; color: #F2A7A0; border-color: #6E332D;"
            )
            rm_btn.clicked.connect(
                lambda _c=False, u=ref.url: self._remove_reference_build(u)
            )
            rl.addWidget(rm_btn)
            self._refs_layout.addWidget(row_frame)

    def _resolve_gemini_api_key(self) -> str:
        """Read GEMINI_API_KEY from the Settings input first, then fall back to env/.env."""
        ui_key = self._gemini_key_edit.text().strip() if hasattr(self, "_gemini_key_edit") else ""
        return ui_key or get_gemini_api_key()

    def _start_build_search(self) -> None:
        api_key = self._resolve_gemini_api_key()
        if not api_key:
            self._search_status.setStyleSheet(f"color: {ACCENT_RED};")
            self._search_status.setText("⚠ Add your Gemini API Key in Settings first.")
            return

        ch = self._current_character
        char_class = ch.char_class if ch else "Duelist"
        asc = ch.ascendancy if ch else ""
        skills = self._get_checked_skills()

        self._search_btn.setEnabled(False)
        self._search_status.setStyleSheet(f"color: {ACCENT_AMBER};")
        self._search_status.setText("Searching online for similar PoE 2 builds...")

        worker = _BuildSearchWorker(
            char_class=char_class,
            ascendancy=asc,
            core_skills=skills,
            api_key=api_key,
            model=self._config.ai.model,
        )
        worker.finished_ok.connect(self._on_search_finished)
        worker.failed.connect(self._on_search_failed)
        self._track_worker(worker)
        worker.start()

    def _on_search_finished(self, builds: list[ReferenceBuild]) -> None:
        self._search_btn.setEnabled(True)
        self._search_results = builds
        self._clear_layout(self._search_results_layout)

        if not builds:
            self._search_status.setStyleSheet(f"color: {ACCENT_AMBER};")
            self._search_status.setText("No matching guides found — try adding a core skill or pasting a URL.")
            return

        is_dir_only = all(b.is_directory for b in builds)
        if is_dir_only:
            self._search_status.setStyleSheet(f"color: {ACCENT_AMBER};")
            self._search_status.setText(
                "Google Search Grounding isn't enabled on this API key — open a search link below, pick a build guide, and paste its URL above:"
            )
        else:
            self._search_status.setStyleSheet(f"color: {ACCENT_GREEN};")
            self._search_status.setText(
                f"Found {len(builds)} similar builds — verify via Open Link ↗ and click + Add:"
            )

        for b in builds[:4]:
            row_frame = QFrame()
            row_frame.setStyleSheet(
                "QFrame { background-color: #161310; border: 1px solid #352B20; border-radius: 3px; }"
            )
            rl = QHBoxLayout(row_frame)
            rl.setContentsMargins(7, 4, 6, 4)
            rl.setSpacing(6)

            txt = f"<b style='color:{TEXT_GOLD};'>{b.title}</b>"
            if b.summary:
                txt += f"<br/><span style='color:#988974; font-size:10px;'>{b.summary}</span>"
            lbl = QLabel(txt)
            lbl.setTextFormat(Qt.TextFormat.RichText)
            lbl.setWordWrap(True)
            rl.addWidget(lbl, 1)

            open_btn = QPushButton("Open Link ↗")
            open_btn.setStyleSheet("padding: 2px 6px; font-size: 10px;")
            open_btn.clicked.connect(
                lambda _c=False, u=b.url: QDesktopServices.openUrl(QUrl(u))
            )
            rl.addWidget(open_btn)

            if not b.is_directory:
                use_btn = QPushButton("+ Add")
                use_btn.setStyleSheet(
                    "padding: 2px 7px; font-size: 10px; background-color: #243320; color: #A6E89A; border-color: #4B7A43;"
                )
                use_btn.clicked.connect(lambda _c=False, ref=b: self._append_reference_build(ref))
                rl.addWidget(use_btn)
            self._search_results_layout.addWidget(row_frame)

    def _on_search_failed(self, err: str) -> None:
        self._search_btn.setEnabled(True)
        self._search_status.setStyleSheet(f"color: {ACCENT_RED};")
        self._search_status.setText(f"⚠ Search failed: {err}")

    def _collect_user_traits(self) -> BuildTraits:
        dmg: list[str] = []
        ail: list[str] = []
        defn: list[str] = []
        excluded: list[str] = []
        for cat, label, cb in self._trait_checkboxes:
            if cb.isChecked():
                if cat == "damage":
                    dmg.append(label)
                elif cat == "ailment":
                    ail.append(label)
                else:
                    defn.append(label)
            else:
                excluded.append(label)
        return BuildTraits(
            weapon_style=self._weapon_style_combo.currentText(),
            damage_types=dmg,
            ailments=ail,
            defenses=defn,
            excluded_traits=excluded,
        )

    def _render_traits_box(self, bp: BuildBlueprint | None) -> None:
        while self._traits_grid.count():
            child = self._traits_grid.takeAt(0)
            if child is not None:
                widget = child.widget()
                if widget is not None:
                    widget.deleteLater()
        self._trait_checkboxes.clear()

        if bp is None:
            self._traits_box.hide()
            return

        traits = bp.traits
        self._set_combo_text(self._weapon_style_combo, traits.weapon_style)

        items: list[tuple[str, str]] = []
        for x in traits.damage_types:
            items.append(("damage", x))
        for x in traits.ailments:
            items.append(("ailment", x))
        for x in traits.defenses:
            items.append(("defense", x))

        # Deduplicate preserving order
        seen: set[str] = set()
        unique_items: list[tuple[str, str]] = []
        for cat, lbl in items:
            if lbl.lower() not in seen:
                seen.add(lbl.lower())
                unique_items.append((cat, lbl))

        cols = 3
        for idx, (cat, lbl) in enumerate(unique_items):
            cb = QCheckBox(lbl)
            cb.setChecked(True)
            self._traits_grid.addWidget(cb, idx // cols, idx % cols)
            self._trait_checkboxes.append((cat, lbl, cb))

        self._traits_box.show()

    def _start_blueprint_synthesis(self, use_custom_traits: bool = False) -> None:
        api_key = self._resolve_gemini_api_key()
        if not api_key:
            self._synth_status.setStyleSheet(f"color: {ACCENT_RED};")
            self._synth_status.setText("⚠ Add your Gemini API Key in Settings first.")
            return

        mode = self._selected_guidance_mode()
        skills = self._get_checked_skills()
        if mode == "strict" and not self._ref_builds:
            self._synth_status.setStyleSheet(f"color: {ACCENT_RED};")
            self._synth_status.setText("⚠ Strict mode requires 1 reference build URL.")
            return

        user_traits = self._collect_user_traits() if use_custom_traits else None

        self._synth_btn.setEnabled(False)
        self._readapt_btn.setEnabled(False)
        self._synth_status.setStyleSheet(f"color: {ACCENT_AMBER};")
        self._synth_status.setText(
            "Re-adapting Build Blueprint to your preferences..."
            if use_custom_traits
            else "Synthesizing Build Blueprint with Gemini..."
        )

        worker = _BlueprintSynthWorker(
            mode=mode,
            core_skills=skills,
            refs=list(self._ref_builds),
            character=self._current_character,
            api_key=api_key,
            model=self._config.ai.model,
            user_traits=user_traits,
        )
        worker.finished_ok.connect(self._on_synth_finished)
        worker.failed.connect(self._on_synth_failed)
        self._track_worker(worker)
        worker.start()

    def _on_synth_finished(self, blueprint: BuildBlueprint) -> None:
        self._synth_btn.setEnabled(True)
        self._readapt_btn.setEnabled(True)
        self._synth_status.setStyleSheet(f"color: {ACCENT_GREEN};")
        self._synth_status.setText(
            f"✓ Build Blueprint saved ({blueprint.mode.upper()} · {blueprint.traits.weapon_style}) — F5 & Side HUD updated!"
        )
        self._render_blueprint(blueprint)
        self.blueprint_synthesized.emit(blueprint)

    def _on_synth_failed(self, err: str) -> None:
        self._synth_btn.setEnabled(True)
        self._readapt_btn.setEnabled(True)
        self._synth_status.setStyleSheet(f"color: {ACCENT_RED};")
        self._synth_status.setText(f"⚠ Synthesis failed: {err}")

    def _start_tree_db_sync(self) -> None:
        self._tree_db_btn.setEnabled(False)
        self._tree_db_btn.setText("Syncing...")
        self._passive_meta.setStyleSheet(f"color: {ACCENT_AMBER};")
        self._passive_meta.setText("Syncing official PoE 2 passive tree from PathOfBuilding-PoE2...")
        self._synth_status.setStyleSheet(f"color: {ACCENT_AMBER};")
        self._synth_status.setText("Downloading official PoE 2 passive tree from PathOfBuilding-PoE2...")
        worker = _TreeDbSyncWorker()
        worker.finished_ok.connect(self._on_tree_db_synced)
        worker.failed.connect(self._on_tree_db_failed)
        self._track_worker(worker)
        worker.start()

    def _on_tree_db_synced(self, version: str, count: int) -> None:
        self._tree_db_btn.setEnabled(True)
        self._tree_db_btn.setText("Sync Tree DB")
        msg = f"✓ Tree DB up to date (v{version}, {count} verified notables & keystones)."
        self._passive_meta.setStyleSheet(f"color: {ACCENT_GREEN};")
        self._passive_meta.setText(msg)
        self._synth_status.setStyleSheet(f"color: {ACCENT_GREEN};")
        self._synth_status.setText(msg)

    def _on_tree_db_failed(self, err: str) -> None:
        self._tree_db_btn.setEnabled(True)
        self._tree_db_btn.setText("Sync Tree DB")
        msg = f"⚠ Tree DB sync failed: {err}"
        self._passive_meta.setStyleSheet(f"color: {ACCENT_RED};")
        self._passive_meta.setText(msg)
        self._synth_status.setStyleSheet(f"color: {ACCENT_RED};")
        self._synth_status.setText(msg)

    def _render_blueprint(self, bp: BuildBlueprint | None) -> None:
        self._render_traits_box(bp)
        if bp is None:
            self._blueprint_view.setText(
                '<span style="color:#988974;">No Build Blueprint synthesized yet.<br/><br/>'
                "Add 1–3 reference guides (or search similar builds), then click <b>Synthesize Build Plan</b>.</span>"
            )
            return

        parts: list[str] = []
        mode_color = "#78C86A" if bp.mode == "flexible" else "#E0AE4F"
        parts.append(
            f'<span style="color:{mode_color}; font-weight:700;">[{bp.mode.upper()} MODE]</span> '
            f'<span style="color:{TEXT_BODY};">{bp.summary}</span>'
        )

        if bp.passive_priorities:
            parts.append(f'<br/><br/><b style="color:{TEXT_GOLD};">Passive Tree Priorities:</b>')
            for p in bp.passive_priorities:
                parts.append(f'<br/>◆ {p}')

        if bp.verified_notables:
            allocated_ids = (
                set(self._current_character.passive_tree.node_ids)
                if self._current_character
                else set()
            )
            parts.append(
                '<br/><br/><b style="color:#E0AE4F;">Verified PoE 2 Passive Notables</b> '
                '<span style="color:#988974; font-size:10.5px;">(100% real PoB2 tree — copy name into PoE 2 search):</span>'
            )
            for node in bp.verified_notables:
                is_alloc = node.id in allocated_ids
                if is_alloc:
                    parts.append(
                        f'<br/><span style="color:{ACCENT_GREEN};"><b>✓ {node.name}</b> '
                        f'<span style="font-size:10.5px;">({node.region}) [Allocated]</span></span>'
                    )
                else:
                    parts.append(
                        f'<br/><span style="color:#F5D27A;"><b>○ {node.name}</b></span> '
                        f'<span style="color:#988974; font-size:10.5px;">({node.region})</span>'
                        f' — <span style="color:#D8CBB8;">{node.reason}</span>'
                    )

        if bp.key_passive_nodes:
            parts.append(
                f'<br/><br/><b style="color:{TEXT_GOLD};">Passive Tree Search Keywords:</b>'
            )
            for kw in bp.key_passive_nodes:
                parts.append(f'<br/>◆ {kw}')

        if bp.slot_targets:
            parts.append(f'<br/><br/><b style="color:{TEXT_GOLD};">Target Affixes by Slot:</b>')
            for slot, affixes in bp.slot_targets.items():
                parts.append(
                    f'<br/><b style="color:#D8CBB8;">{slot}:</b> '
                    f'<span style="color:#B9AC98;">{", ".join(affixes)}</span>'
                )

        if bp.key_uniques:
            parts.append(
                f'<br/><br/><b style="color:#C86A28;">Key Uniques:</b> '
                f'<span style="color:#E5C8A6;">{", ".join(bp.key_uniques)}</span>'
            )

        self._blueprint_view.setText("".join(parts))

    def _build_hotkeys_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 10, 0, 0)

        card = QFrame()
        card.setObjectName("SectionCard")
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(16, 14, 16, 14)
        c_lay.setSpacing(12)

        title = QLabel("Single-Key Global Hotkeys (Steam Input Safe)")
        title.setObjectName("SectionTitle")
        c_lay.addWidget(title)

        info = QLabel(
            "Every action uses a single function/navigation key — no Alt combinations and no low-level keyboard hooks. "
            "Pressing your Inspect key while hovering an item in PoE 2 automatically triggers item copy and opens the popup."
        )
        info.setObjectName("MutedText")
        info.setWordWrap(True)
        c_lay.addWidget(info)

        form = QFormLayout()
        form.setSpacing(10)

        self._hk_inspect = self._make_key_combo()
        self._hk_equip = self._make_key_combo()
        self._hk_toggle = self._make_key_combo()
        self._hk_sync = self._make_key_combo()
        self._hk_hud = self._make_key_combo()

        form.addRow("Inspect hovered item:", self._hk_inspect)
        form.addRow("Mark last item as equipped:", self._hk_equip)
        form.addRow("Show / Hide Advisor window:", self._hk_toggle)
        form.addRow("Open Build Sync tab:", self._hk_sync)
        form.addRow("Toggle In-Game Side HUD:", self._hk_hud)
        c_lay.addLayout(form)

        btn_row = QHBoxLayout()
        save_hk_btn = QPushButton("Apply && Save Hotkeys")
        save_hk_btn.clicked.connect(self._save_hotkeys)
        btn_row.addWidget(save_hk_btn)

        self._hk_feedback = QLabel("")
        btn_row.addWidget(self._hk_feedback, 1)
        c_lay.addLayout(btn_row)
        c_lay.addStretch(1)

        layout.addWidget(card, 1)
        return page

    def _make_key_combo(self) -> QComboBox:
        combo = QComboBox()
        combo.addItems(SINGLE_KEY_OPTIONS)
        combo.setFixedWidth(150)
        return combo

    def _build_settings_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 10, 0, 0)

        card = QFrame()
        card.setObjectName("SectionCard")
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(16, 14, 16, 14)
        c_lay.setSpacing(11)

        title = QLabel("Overlay & AI Settings")
        title.setObjectName("SectionTitle")
        c_lay.addWidget(title)

        form = QFormLayout()
        form.setSpacing(10)

        self._provider_combo = QComboBox()
        self._provider_combo.addItems(["gemini", "openai", "ollama"])
        self._provider_combo.setFixedWidth(180)
        form.addRow("AI Provider:", self._provider_combo)

        initial_models = load_cached_gemini_models()

        self._model_combo = QComboBox()
        self._model_combo.setEditable(True)
        self._model_combo.addItems(rank_models_for_primary(initial_models))
        self._model_combo.setFixedWidth(260)
        form.addRow("AI Model:", self._model_combo)

        key_row_widget = QWidget()
        key_row = QHBoxLayout(key_row_widget)
        key_row.setContentsMargins(0, 0, 0, 0)
        key_row.setSpacing(8)

        self._gemini_key_edit = QLineEdit()
        self._gemini_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self._gemini_key_edit.setPlaceholderText("Paste your personal GEMINI_API_KEY (saved to .env)")
        self._gemini_key_edit.setFixedWidth(300)
        key_row.addWidget(self._gemini_key_edit)

        self._refresh_models_btn = QPushButton("Refresh Models ↻")
        self._refresh_models_btn.setToolTip("Query Gemini API for models available on this API key")
        self._refresh_models_btn.clicked.connect(lambda: self.refresh_gemini_models(silent=False))
        key_row.addWidget(self._refresh_models_btn)
        key_row.addStretch(1)
        form.addRow("Gemini API Key:", key_row_widget)

        self._pos_combo = QComboBox()
        self._pos_combo.addItems(["top_right", "top_left", "near_cursor"])
        self._pos_combo.setFixedWidth(180)
        form.addRow("Popup Position:", self._pos_combo)

        self._autohide_spin = QSpinBox()
        self._autohide_spin.setRange(0, 30)
        self._autohide_spin.setSuffix(" s (0 = stay open)")
        self._autohide_spin.setFixedWidth(180)
        form.addRow("Popup Auto-Hide:", self._autohide_spin)

        self._log_path_edit = QLineEdit()
        self._log_path_edit.setPlaceholderText("Auto-detected Client.txt if left blank")
        self._log_path_edit.setFixedWidth(320)
        form.addRow("PoE 2 Client.txt:", self._log_path_edit)

        c_lay.addLayout(form)

        self._dev_mode_cb = QCheckBox("Dev Mode (allow clipboard & F5 testing outside Path of Exile 2)")
        c_lay.addWidget(self._dev_mode_cb)

        self._startup_win_cb = QCheckBox("Open Advisor window automatically on startup")
        c_lay.addWidget(self._startup_win_cb)

        # Debug & AI Judge (LLM-as-a-Judge)
        judge_box = QFrame()
        judge_box.setStyleSheet(
            "QFrame { background-color: #15110E; border: 1px solid #3D3123; border-radius: 3px; }"
        )
        j_lay = QVBoxLayout(judge_box)
        j_lay.setContentsMargins(12, 10, 12, 10)
        j_lay.setSpacing(8)

        j_title = QLabel("Debug & AI Judge")
        j_title.setStyleSheet(f"color: {TEXT_GOLD}; font-weight: 700; font-size: 12px; border: none;")
        j_lay.addWidget(j_title)

        j_mode_row = QHBoxLayout()
        j_mode_row.setSpacing(10)
        j_mode_lbl = QLabel("Verification Mode:")
        j_mode_lbl.setStyleSheet("border: none;")
        j_mode_row.addWidget(j_mode_lbl)

        self._ai_judge_mode_combo = QComboBox()
        self._ai_judge_mode_combo.addItem("Off", "off")
        self._ai_judge_mode_combo.addItem("Offline Recorder only (recommended — 0 API calls in-game)", "recorder")
        self._ai_judge_mode_combo.addItem("Live AI Judge in-game", "live")
        self._ai_judge_mode_combo.setFixedWidth(360)
        self._ai_judge_mode_combo.setToolTip(
            "Offline Recorder saves interesting scans to logs/scan_history.jsonl at 0 API cost "
            "for batch verification via scripts/batch_judge.py. Live AI Judge verifies in-game in real time."
        )
        j_mode_row.addWidget(self._ai_judge_mode_combo)
        j_mode_row.addStretch(1)
        j_lay.addLayout(j_mode_row)

        j_row = QHBoxLayout()
        j_row.setSpacing(10)
        j_model_lbl = QLabel("AI Judge Model:")
        j_model_lbl.setStyleSheet("border: none;")
        j_row.addWidget(j_model_lbl)

        self._ai_judge_model_combo = QComboBox()
        self._ai_judge_model_combo.setEditable(True)
        self._ai_judge_model_combo.addItems(rank_models_for_judge(initial_models))
        self._ai_judge_model_combo.setFixedWidth(240)
        j_row.addWidget(self._ai_judge_model_combo)

        self._anomalies_count_lbl = QLabel("")
        self._anomalies_count_lbl.setObjectName("MutedText")
        self._anomalies_count_lbl.setStyleSheet("border: none;")
        j_row.addWidget(self._anomalies_count_lbl)

        j_row.addStretch(1)

        open_anom_btn = QPushButton("Open Anomalies Log ↗")
        open_anom_btn.setToolTip(f"Open {ANOMALIES_LOG_PATH}")
        open_anom_btn.clicked.connect(self._open_anomalies_log)
        j_row.addWidget(open_anom_btn)
        j_lay.addLayout(j_row)

        c_lay.addWidget(judge_box)

        btn_row = QHBoxLayout()
        save_btn = QPushButton("Save Settings")
        save_btn.clicked.connect(self._save_settings)
        btn_row.addWidget(save_btn)

        self._test_conn_btn = QPushButton("Test Connection ⚡")
        self._test_conn_btn.setToolTip(
            "Send a real 1-token ping to AI Model (and AI Judge Model if enabled)"
        )
        self._test_conn_btn.clicked.connect(self._test_gemini_connection)
        btn_row.addWidget(self._test_conn_btn)

        self._settings_feedback = QLabel("")
        self._settings_feedback.setWordWrap(True)
        btn_row.addWidget(self._settings_feedback, 1)
        c_lay.addLayout(btn_row)
        c_lay.addStretch(1)

        layout.addWidget(card, 1)
        return page

    def _build_logs_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 10, 0, 0)

        card = QFrame()
        card.setObjectName("SectionCard")
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(16, 14, 16, 14)
        c_lay.setSpacing(10)

        header_row = QHBoxLayout()
        title = QLabel("Live Activity & Diagnostic Logs")
        title.setObjectName("SectionTitle")
        header_row.addWidget(title)
        header_row.addStretch(1)

        self._log_view = QPlainTextEdit()
        clear_btn = QPushButton("Clear")
        clear_btn.setToolTip("Clear the live log view")
        clear_btn.clicked.connect(self._log_view.clear)
        header_row.addWidget(clear_btn)

        open_btn = QPushButton("Open app.log ↗")
        open_btn.setToolTip(f"Open {LOG_FILE_PATH}")
        open_btn.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(LOG_FILE_PATH)))
        )
        header_row.addWidget(open_btn)
        c_lay.addLayout(header_row)

        info = QLabel(
            f"Real-time F5 scan activity, Gemini AI latency/errors, and crash diagnostics. "
            f"Also saved automatically to {LOG_FILE_PATH.name}."
        )
        info.setObjectName("MutedText")
        info.setWordWrap(True)
        c_lay.addWidget(info)

        self._log_view.setReadOnly(True)
        self._log_view.setMaximumBlockCount(500)
        self._log_view.setPlaceholderText("Waiting for events... Press F5 in Path of Exile 2 to inspect an item.")
        self._log_view.setStyleSheet(
            "QPlainTextEdit { "
            "background-color: #110E0B; "
            "color: #D8CBB8; "
            "border: 1px solid #3D3123; "
            "border-radius: 3px; "
            "padding: 8px; "
            "font-family: 'Cascadia Mono', 'Consolas', monospace; "
            "font-size: 11px; "
            "}"
        )
        c_lay.addWidget(self._log_view, 1)

        layout.addWidget(card, 1)
        return page

    def _build_guide_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 10, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; }")

        card = QFrame()
        card.setObjectName("SectionCard")
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(18, 14, 18, 14)
        c_lay.setSpacing(10)

        guide_html = (
            f'<h3 style="color:{TEXT_GOLD}; margin:0;">Quick Start — 4 Steps</h3>'
            f'<ol style="color:{TEXT_BODY}; font-size:12px; line-height:1.5;">'
            '<li><b>Profile Setup:</b> Create or pick your character profile in the top bar and paste your '
            'personal <b>Gemini API Key</b> in <b>Settings</b> (optional — Tier 1 local rules work offline).</li>'
            '<li><b>poe.ninja → Paste PoB Code:</b> In <b>My Gear</b> or <b>Build &amp; Guides → Overview</b>, '
            'save your character\'s <b>poe.ninja URL</b> and click <b>Open Link</b> to open it in your browser, '
            'copy the PoB2 export code (<i>Copy Path of Building code to clipboard</i>), then click '
            '<b>Paste PoB Code</b>. (Direct HTTP auto-sync is disabled because Cloudflare blocks automated requests.)</li>'
            '<li><b>Build &amp; Guides (5 Sub-Tabs):</b> '
            '<b>Overview</b> (KPI summary, Build Import &amp; Tree DB sync), '
            '<b>Skills</b> (Core Skills with automatic Support Gem filtering), '
            '<b>Guides &amp; AI</b> (reference URLs &amp; Blueprint synthesis for <i>vs Build</i> scoring), '
            '<b>Tree Roadmap</b> (Passive Tree Diff &amp; AI roadmap), and '
            '<b>Quests</b> (Act 1–5 permanent rewards).</li>'
            '<li><b>Scan In-Game:</b> Play in <i>Windowed Fullscreen</i>, hover any item, and press '
            '<b>F5</b> to evaluate (<b>F6</b> to mark equipped, <b>F9</b> to toggle the Side HUD).</li>'
            '</ol>'
            f'<h3 style="color:{TEXT_GOLD}; margin-top:10px;">Verdict Legend</h3>'
            f'<ul style="color:{TEXT_BODY}; font-size:12px; line-height:1.5;">'
            '<li><b style="color:#F5D27A;">KEEP FOR TRADE:</b> High player-market value (Orb of Chance bases like '
            'Heavy Belt, sought-after Uniques, or meta Rares). Always checked first.</li>'
            '<li><b style="color:#78C86A;">EQUIP:</b> Clear safe upgrade over your equipped slot without breaking '
            'uncapped resistances, Life, or Boots Movement Speed.</li>'
            '<li><b style="color:#6EC1E4;">SIDEGRADE:</b> Close trade-off or situational resistance/defense swap '
            '(compare <i>vs Equip</i> and <i>vs Build</i>).</li>'
            '<li><b style="color:#8AE8F5;">CRAFT / REGAL:</b> Promising Magic base worth Augmenting/Regaling '
            '(never suggested on wrong defense bases or dead mods).</li>'
            '<li><b style="color:#B9AC98;">DISENCHANT / SALVAGE / SELL:</b> Safe disposal routing '
            '(sockets/quality → Salvage; Rare/Unique trash → Disenchant; otherwise Sell).</li>'
            '</ul>'
            f'<h3 style="color:{TEXT_GOLD}; margin-top:10px;">Key PoE 2 Mechanics Handled</h3>'
            f'<ul style="color:{TEXT_BODY}; font-size:12px; line-height:1.5;">'
            '<li><b>Iron Reflexes:</b> When detected in your passive tree, all Evasion Rating converts 1:1 into '
            'Armour across scoring, <i>vs Build</i> fit, and AI prompts.</li>'
            '<li><b>Bejewelled:</b> Bejewelled items cannot accept Artificer\'s Orbs or Rune sockets — socket/rune '
            'advice is automatically suppressed on them.</li>'
            '<li><b>Passive Tree &amp; AI Progression Roadmap:</b> Resolves <code>isSwitchable</code> nodes per '
            'character class (e.g. <i>Armed to the Teeth</i> for Duelist instead of base <i>Ricochet</i>). '
            'The roadmap separates <i>TO ADD</i> (factoring tree distance / anoint candidates), '
            '<i>TO REMOVE (Respec)</i>, and <i>OPTIONAL / LONG-TERM / TRANSITIONAL</i> (preserving hybrid '
            'multi-stat and synergy nodes), with an automatic guardrail that moves contradictory respec notes '
            '(like <i>Iron Reflexes</i>) to <i>OPTIONAL</i>.</li>'
            '<li><b>Quest Rewards (Act 1–5):</b> Configure all 16 permanent campaign rewards (9 fixed + 7 choice '
            'dropdowns showing each option\'s real stats and updating totals live). Click <b>Save Quests</b> '
            'to confirm (<code>✓ Saved</code>), mark <b>Home → Profile Readiness</b> as <i>[OK]</i>, and pass '
            'the summary to AI without double-counting PoB2 <code>&lt;PlayerStat&gt;</code> values.</li>'
            '</ul>'
        )
        lbl = QLabel(guide_html)
        lbl.setWordWrap(True)
        lbl.setTextFormat(Qt.TextFormat.RichText)
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        c_lay.addWidget(lbl)
        c_lay.addStretch(1)

        scroll.setWidget(card)
        layout.addWidget(scroll, 1)
        return page

    def append_log(self, line: str) -> None:
        if hasattr(self, "_log_view"):
            self._log_view.appendPlainText(line)

    def update_live_zone(
        self, zone: str, area_level: int, deaths_in_zone: int, log_detected: bool
    ) -> None:
        if not log_detected:
            self._char_line_zone.setText("✓ Live zone (Client.txt): not found — set path in Settings if needed")
            return
        lvl_txt = f" (Area Lvl {area_level})" if area_level > 0 else ""
        deaths_txt = f" · Deaths here: {deaths_in_zone}" if deaths_in_zone > 0 else ""
        self._char_line_zone.setText(f"✓ Live zone: {zone or '—'}{lvl_txt}{deaths_txt}")

    def _update_vendor_regex_preview(self) -> None:
        if not hasattr(self, "_vendor_preset_combo"):
            return
        raw_preset = self._vendor_preset_combo.currentData()
        preset: VendorPreset = (
            raw_preset
            if raw_preset in ("smart", "res", "weapon", "boots", "defence")
            else "smart"
        )
        regex = generate_vendor_search(self._current_profile, self._current_gear, preset=preset)
        self._vendor_regex_edit.setText(regex)
        self._vendor_copy_lbl.setText(f"{len(regex)}/50")

    def _copy_vendor_regex(self) -> None:
        text = self._vendor_regex_edit.text().strip()
        if not text:
            return
        cb = QGuiApplication.clipboard()
        if cb is not None:
            cb.setText(text)
        self._vendor_copy_lbl.setStyleSheet(f"color: {ACCENT_GREEN};")
        self._vendor_copy_lbl.setText(f"✓ Copied ({len(text)}/50)")

    def _track_worker(self, worker: QThread) -> None:
        self._active_workers.add(worker)
        worker.finished.connect(lambda w=worker: self._cleanup_worker(w))

    def _cleanup_worker(self, worker: QThread) -> None:
        self._active_workers.discard(worker)
        worker.deleteLater()

    def wait_for_workers(self, timeout_ms: int = 500) -> None:
        for worker in list(self._active_workers):
            if worker.isRunning():
                worker.wait(timeout_ms)

    def refresh_profiles(self, profiles: list[str], active_profile: str) -> None:
        self._profile_combo.blockSignals(True)
        self._profile_combo.clear()
        self._profile_combo.addItems(profiles)
        idx = self._profile_combo.findText(active_profile)
        if idx >= 0:
            self._profile_combo.setCurrentIndex(idx)
        self._profile_combo.blockSignals(False)
        self._del_prof_btn.setEnabled(len(profiles) > 1)

    def _on_profile_combo_changed(self, name: str) -> None:
        if name:
            self.profile_switched.emit(name)

    def _prompt_new_profile(self) -> None:
        name, ok = QInputDialog.getText(
            self,
            "New Character Profile",
            "Enter a name for the new character profile (e.g. TestHero, Stormweaver):",
        )
        if ok and name.strip():
            self.profile_created.emit(name.strip())

    def _prompt_rename_profile(self) -> None:
        current = self._profile_combo.currentText()
        if not current:
            return
        new_name, ok = QInputDialog.getText(
            self,
            "Rename Character Profile",
            f"Enter a new name for '{current}':",
            text=current,
        )
        if not ok or not new_name.strip():
            return
        self.profile_renamed.emit(current, new_name.strip())

    def show_warning(self, title: str, message: str) -> None:
        QMessageBox.warning(self, title, message)

    def _prompt_delete_profile(self) -> None:
        current = self._profile_combo.currentText()
        if not current:
            return
        reply = QMessageBox.question(
            self,
            "Delete Character Profile",
            f"Delete profile '{current}' and its saved gear?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.profile_deleted.emit(current)

    # Live Build & Gear Refresh

    def refresh_build_view(
        self,
        profile: BuildProfile | None,
        gear: EquippedGearState,
        blueprint: BuildBlueprint | None = None,
        upgrade_goals: list[str] | None = None,
    ) -> None:
        self._current_profile = profile
        self._current_gear = gear
        self._update_vendor_regex_preview()
        # Sync Blueprint & Reference Guides
        if blueprint is not None:
            self._ref_builds = list(blueprint.reference_builds)
            idx = self._mode_combo.findData(blueprint.mode)
            if idx >= 0:
                self._mode_combo.blockSignals(True)
                self._mode_combo.setCurrentIndex(idx)
                self._mode_combo.blockSignals(False)
        else:
            self._ref_builds = []
        self._render_reference_builds()
        self._render_blueprint(blueprint)
        # Update Gear Table
        for row_idx, slot in enumerate(CANONICAL_SLOTS):
            eq = gear.slots.get(slot)
            self._gear_table.setItem(row_idx, 0, QTableWidgetItem(slot))
            if eq is None:
                self._gear_table.setItem(row_idx, 1, QTableWidgetItem("—"))
                self._gear_table.setItem(row_idx, 2, QTableWidgetItem("—"))
                self._gear_table.setItem(row_idx, 3, QTableWidgetItem("Empty slot"))
                self._gear_table.setItem(row_idx, 4, QTableWidgetItem("0"))
                self._gear_table.removeCellWidget(row_idx, 5)
                self._gear_table.setItem(row_idx, 5, QTableWidgetItem(""))
                continue

            item = eq.item
            st = eq.stats
            summary_parts: list[str] = []
            if item.weapon and item.weapon.total_dps > 0:
                summary_parts.append(f"DPS {item.weapon.total_dps:.0f}")
            if st.max_life:
                summary_parts.append(f"+{st.max_life} Life")
            res_bits = []
            if st.fire_res:
                res_bits.append(f"F:{st.fire_res}%")
            if st.cold_res:
                res_bits.append(f"C:{st.cold_res}%")
            if st.lightning_res:
                res_bits.append(f"L:{st.lightning_res}%")
            if st.chaos_res:
                res_bits.append(f"Ch:{st.chaos_res}%")
            if res_bits:
                summary_parts.append(" ".join(res_bits))
            if st.movement_speed:
                summary_parts.append(f"+{st.movement_speed}% MS")

            self._gear_table.setItem(row_idx, 1, QTableWidgetItem(item.display_title))
            self._gear_table.setItem(row_idx, 2, QTableWidgetItem(str(item.item_level or "—")))
            self._gear_table.setItem(
                row_idx, 3, QTableWidgetItem(" · ".join(summary_parts) or "—")
            )
            self._gear_table.setItem(row_idx, 4, QTableWidgetItem(f"{eq.slot_score:.0f}"))

            rm_btn = QPushButton("Remove")
            rm_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            rm_btn.setToolTip(f"Clear {slot}")
            rm_btn.setStyleSheet(
                "QPushButton { background-color: #361C19; color: #F2A7A0; "
                "border: 1px solid #6E332D; border-radius: 2px; padding: 2px 6px; "
                "font-family: 'Segoe UI', sans-serif; font-size: 10.5px; }"
                "QPushButton:hover { background-color: #542722; color: #FFFFFF; border-color: #B54A42; }"
            )
            rm_btn.clicked.connect(lambda _checked=False, s=slot: self.slot_clear_requested.emit(s))
            self._gear_table.setCellWidget(row_idx, 5, rm_btn)

        if profile is None:
            self._current_character = None
            self._current_blueprint = blueprint
            self._refresh_readiness_panel(None, blueprint)
            self._char_line_1.setText("✓ No build synced yet — open My Gear to import PoB2")
            self._char_line_2.setText(f"✓ Gear: {len(gear.slots)} slots tracked")
            self._char_line_3.setText("✓ Resistances: —")
            self._char_line_4.setText("✓ Attribute margins: —")
            self._passive_points_lbl.setText("0 Passive Points")
            self._passive_meta.setText("Tree version: —  •  Snapshot hash: —")
            self._archetype_edit.setText("")
            self._skills_list.clear()
            self._skill_checkboxes.clear()
            self._skills_saved_lbl.setText("Saved skills: none yet")
            self._char_line_5.setText("✓ Core skills: —")
            self._upgrades_label.setText(
                f'<span style="color:{ACCENT_AMBER};">▲ Import a Path of Building 2 code in <b>My Gear</b> '
                "or equip items in-game with F5 → F6.</span>"
            )
            return

        # Update Home Character Summary
        ch = profile.character
        self._current_character = ch
        self._current_blueprint = blueprint
        self._refresh_tree_diff_panel(ch, blueprint)
        self._refresh_local_tree_panel(ch)
        self._refresh_quests_panel(profile)
        self._refresh_poeninja_url_fields(profile)
        self._refresh_readiness_panel(profile, blueprint)
        asc = f" · {ch.ascendancy}" if ch.ascendancy else ""
        ai_tag = " (Gemini profile)" if profile.ai_synthesized else " (local profile)"
        self._char_line_1.setText(
            f"✓ {ch.name} · {ch.char_class}{asc} · Lvl {ch.level}  [{ch.archetype}]{ai_tag}"
        )
        self._char_line_2.setText(f"✓ Gear: {len(gear.slots)} slots tracked (hash {profile.profile_hash[:8]})")

        rt = profile.res_totals
        self._char_line_3.setText(
            f"✓ Resistances: Fire {rt.get('fire', 0)}% · Cold {rt.get('cold', 0)}% · "
            f"Lightning {rt.get('lightning', 0)}% · Chaos {rt.get('chaos', 0)}%"
        )

        am = profile.attr_margins
        self._char_line_4.setText(
            f"✓ Attribute margins vs reqs: Str {am.get('str', 0):+d} · "
            f"Dex {am.get('dex', 0):+d} · Int {am.get('int', 0):+d}"
        )

        # Update Build & Guides Tab (Passive points + Core Skills + Class selector)
        pt = ch.passive_tree
        ver = pt.tree_version or "—"
        thash = pt.tree_hash or "—"
        self._passive_points_lbl.setText(f"{pt.node_count} Passive Points Allocated")
        self._passive_meta.setText(f"Tree version: {ver}  •  Snapshot hash: {thash}")
        self._archetype_edit.setText(ch.archetype)
        self._set_combo_text(self._class_skill_combo, ch.char_class)

        self._skills_list.clear()
        self._skill_checkboxes.clear()
        for sk in ch.skills:
            self._add_skill_row(sk, checked=True)

        prof_name = self._profile_combo.currentText() or "default"
        sk_preview = ", ".join(ch.skills) if ch.skills else "none"
        self._skills_saved_lbl.setStyleSheet(f"color: {ACCENT_GREEN if ch.skills else '#988974'};")
        self._skills_saved_lbl.setText(f"Saved on profile '{prof_name}': {sk_preview}")
        self._char_line_5.setText(f"✓ Core skills: {sk_preview}")

        # Update Next Up / Upgrade Goals (combine live res/attr notes + Blueprint slot goals)
        lines: list[str] = []
        if upgrade_goals:
            for g in upgrade_goals:
                lines.append(f'<span style="color:{TEXT_GOLD};">★ {g}</span>')
        for note in profile.upgrade_notes[:2]:
            lines.append(f'<span style="color:{ACCENT_AMBER};">▲ {note}</span>')
        if not lines:
            lines.append(
                f'<span style="color:{ACCENT_GREEN};">✓ Resistances capped and attribute margins healthy!</span>'
            )
        self._upgrades_label.setText("<br/>".join(lines))

    # poe.ninja Character Link Actions

    @staticmethod
    def _is_valid_http_url(raw_url: str) -> bool:
        url_txt = raw_url.strip()
        if not url_txt:
            return False
        parsed = QUrl(url_txt)
        return parsed.isValid() and parsed.scheme() in ("http", "https") and bool(parsed.host())

    def _refresh_poeninja_url_fields(self, profile: BuildProfile | None) -> None:
        url_txt = profile.poeninja_url.strip() if profile is not None else ""
        self._sync_poeninja_url_widgets(url_txt, source=None)

    def _sync_poeninja_url_widgets(self, url_txt: str, source: str | None) -> None:
        valid = self._is_valid_http_url(url_txt)
        if source != "gear" and hasattr(self, "_gear_poeninja_url_input"):
            self._gear_poeninja_url_input.blockSignals(True)
            self._gear_poeninja_url_input.setText(url_txt)
            self._gear_poeninja_url_input.blockSignals(False)
        if source != "overview" and hasattr(self, "_overview_poeninja_url_input"):
            self._overview_poeninja_url_input.blockSignals(True)
            self._overview_poeninja_url_input.setText(url_txt)
            self._overview_poeninja_url_input.blockSignals(False)
        if hasattr(self, "_gear_open_poeninja_btn"):
            self._gear_open_poeninja_btn.setEnabled(valid)
        if hasattr(self, "_overview_open_poeninja_btn"):
            self._overview_open_poeninja_btn.setEnabled(valid)

    def _on_poeninja_url_text_changed(self, text: str, source: str) -> None:
        self._sync_poeninja_url_widgets(text.strip(), source=source)

    def _on_poeninja_url_editing_finished(self, source: str) -> None:
        widget = (
            self._gear_poeninja_url_input
            if source == "gear"
            else self._overview_poeninja_url_input
        )
        url_txt = widget.text().strip()
        self._sync_poeninja_url_widgets(url_txt, source=source)
        current_saved = (
            self._current_profile.poeninja_url.strip()
            if self._current_profile is not None
            else ""
        )
        if url_txt != current_saved:
            if self._current_profile is not None:
                self._current_profile.poeninja_url = url_txt
            self.poeninja_url_saved.emit(url_txt)

    def _on_open_poeninja_url_clicked(self, source: str) -> None:
        widget = (
            self._gear_poeninja_url_input
            if source == "gear"
            else self._overview_poeninja_url_input
        )
        url_txt = widget.text().strip()
        self._on_poeninja_url_editing_finished(source=source)
        if not self._is_valid_http_url(url_txt):
            msg = "Enter a valid http:// or https:// poe.ninja character URL first."
            self._import_status.setText(msg)
            self._overview_import_status.setText(msg)
            return
        QDesktopServices.openUrl(QUrl(url_txt))

    # Build Import Actions

    @staticmethod
    def _is_valid_pob_or_url(raw: str) -> bool:
        cleaned = raw.strip()
        if not cleaned or not cleaned.isascii():
            return False
        low = cleaned.lower()
        if low.startswith(("https://pobb.in/", "http://pobb.in/", "https://poe.ninja/", "http://poe.ninja/")):
            return True
        # Valid PoB2 base64/urlsafe-base64 export code: ASCII, no whitespace, length >= 16
        return len(cleaned) >= 16 and not any(ch.isspace() for ch in cleaned)

    def _start_build_import(self) -> None:
        raw = ""
        cb = QGuiApplication.clipboard()
        if cb is not None:
            raw = (cb.text() or "").strip()

        if not self._is_valid_pob_or_url(raw):
            self._import_status.setStyleSheet(f"color: {ACCENT_AMBER};")
            self._import_status.setText(
                "Clipboard does not contain a valid PoB2 code (use 'Copy Path of Building code' on poe.ninja)"
            )
            pasted, ok = QInputDialog.getMultiLineText(
                self,
                "Paste PoB2 Code",
                "Clipboard did not contain a valid PoB2 code. Paste your Path of Building 2 code or pobb.in link:",
                "",
            )
            if not ok or not pasted.strip():
                return
            raw = pasted.strip()
            if not self._is_valid_pob_or_url(raw):
                self._import_status.setStyleSheet(f"color: {ACCENT_RED};")
                self._import_status.setText(
                    "Clipboard does not contain a valid PoB2 code (use 'Copy Path of Building code' on poe.ninja)"
                )
                return

        self._import_btn.setEnabled(False)
        self._import_status.setStyleSheet(f"color: {ACCENT_AMBER};")
        self._import_status.setText("Importing build and synthesizing profile...")

        worker = _BuildImportWorker(raw)
        worker.finished_ok.connect(self._on_import_finished)
        worker.failed.connect(self._on_import_failed)
        self._track_worker(worker)
        worker.start()

    def _on_import_finished(self, result: BuildImportResult) -> None:
        from datetime import datetime

        self._import_btn.setEnabled(True)
        ts = datetime.now().strftime("%H:%M")
        node_cnt = len(result.character.passive_tree.node_ids)
        summary = f"Last imported: {result.character.name} ({len(result.equipped_items)} slots, {node_cnt} nodes) · {ts}"
        self._gear_last_import_lbl.setStyleSheet(f"color: {ACCENT_GREEN};")
        self._gear_last_import_lbl.setText(summary)
        if hasattr(self, "_overview_import_status"):
            self._overview_import_status.setStyleSheet(f"color: {ACCENT_GREEN};")
            self._overview_import_status.setText(f"✓ {summary}")
        self._import_status.setStyleSheet(f"color: {ACCENT_GREEN};")
        self._import_status.setText(
            f"✓ Imported {result.character.name} ({len(result.equipped_items)} slots) — profile updated!"
        )
        self.build_imported.emit(result)

    def _on_import_failed(self, err_msg: str) -> None:
        self._import_btn.setEnabled(True)
        self._import_status.setStyleSheet(f"color: {ACCENT_RED};")
        self._import_status.setText(f"⚠ Import failed: {err_msg}")

    # State Sync & Config Actions

    def _sync_ui_from_config(self) -> None:
        hk = self._config.hotkeys
        self._armed_label.setText(f"Overlay armed: hover an item and press {hk.inspect_item}")
        self._qk_inspect.setText(hk.inspect_item)
        self._qk_equip.setText(hk.mark_equipped)
        self._qk_toggle.setText(hk.toggle_window)
        self._qk_sync.setText(hk.sync_build)
        self._qk_hud.setText(hk.toggle_hud)

        self._set_combo_text(self._hk_inspect, hk.inspect_item)
        self._set_combo_text(self._hk_equip, hk.mark_equipped)
        self._set_combo_text(self._hk_toggle, hk.toggle_window)
        self._set_combo_text(self._hk_sync, hk.sync_build)
        self._set_combo_text(self._hk_hud, hk.toggle_hud)

        self._set_combo_text(self._provider_combo, self._config.ai.provider)
        self._model_combo.setCurrentText(self._config.ai.model)
        self._gemini_key_edit.setText(get_gemini_api_key())
        self._set_combo_text(self._pos_combo, self._config.overlay.popup_position)
        self._autohide_spin.setValue(self._config.overlay.auto_hide_ms // 1000)
        self._log_path_edit.setText(self._config.poe2_log_path)
        self._dev_mode_cb.setChecked(self._config.dev_mode)
        self._startup_win_cb.setChecked(self._config.overlay.open_window_on_startup)
        eff_mode = (
            self._config.ai_judge_mode
            if self._config.ai_judge_mode in ("recorder", "live")
            else ("live" if self._config.ai_judge_enabled else "off")
        )
        mode_idx = self._ai_judge_mode_combo.findData(eff_mode)
        if mode_idx >= 0:
            self._ai_judge_mode_combo.setCurrentIndex(mode_idx)
        self._ai_judge_model_combo.setCurrentText(self._config.ai_judge_model)
        self._anomaly_count_cache = count_anomalies()
        self._pending_scans_cache = count_unjudged_scans()
        self._refresh_judge_counters_label()

        self._opacity_slider.blockSignals(True)
        self._opacity_slider.setValue(int(round(self._config.overlay.window_opacity * 100)))
        self._opacity_slider.blockSignals(False)

        mode_txt = "ON (triggers anywhere)" if self._config.dev_mode else "OFF (Path of Exile 2 only)"
        key_txt = "configured" if get_gemini_api_key() else "not set yet"
        self._char_line_6.setText(
            f"✓ Dev Mode: {mode_txt}  •  Gemini key: {key_txt}"
        )

    @staticmethod
    def _set_combo_text(combo: QComboBox, value: str) -> None:
        idx = combo.findText(value, Qt.MatchFlag.MatchFixedString)
        if idx >= 0:
            combo.setCurrentIndex(idx)

    def set_hotkey_status(self, results: dict[str, bool]) -> None:
        failed = [name for name, ok in results.items() if not ok]
        if not failed:
            self._hk_feedback.setStyleSheet(f"color: {ACCENT_GREEN};")
            self._hk_feedback.setText("✓ All hotkeys registered and saved.")
        else:
            self._hk_feedback.setStyleSheet(f"color: {ACCENT_RED};")
            self._hk_feedback.setText(f"⚠ Could not register: {', '.join(failed)} (already in use?)")

    def _save_hotkeys(self) -> None:
        chosen = [
            self._hk_inspect.currentText(),
            self._hk_equip.currentText(),
            self._hk_toggle.currentText(),
            self._hk_sync.currentText(),
            self._hk_hud.currentText(),
        ]
        if len(set(chosen)) != len(chosen):
            self._hk_feedback.setStyleSheet(f"color: {ACCENT_RED};")
            self._hk_feedback.setText("⚠ Each action must use a different key.")
            return

        self._config.hotkeys.inspect_item = chosen[0]
        self._config.hotkeys.mark_equipped = chosen[1]
        self._config.hotkeys.toggle_window = chosen[2]
        self._config.hotkeys.sync_build = chosen[3]
        self._config.hotkeys.toggle_hud = chosen[4]
        self._config.save()
        self._sync_ui_from_config()
        self._refresh_readiness_panel(self._current_profile, self._current_blueprint)
        self.config_updated.emit(self._config)

    def _save_settings(self) -> None:
        self._config.ai.provider = self._provider_combo.currentText()  # type: ignore[assignment]
        self._config.ai.model = self._model_combo.currentText().strip() or "gemini-3.5-flash-lite"
        self._config.overlay.popup_position = self._pos_combo.currentText()  # type: ignore[assignment]
        self._config.overlay.auto_hide_ms = self._autohide_spin.value() * 1000
        self._config.poe2_log_path = self._log_path_edit.text().strip()
        self._config.dev_mode = self._dev_mode_cb.isChecked()
        self._config.overlay.open_window_on_startup = self._startup_win_cb.isChecked()
        chosen_mode = str(self._ai_judge_mode_combo.currentData() or "off")
        self._config.ai_judge_mode = chosen_mode  # type: ignore[assignment]
        self._config.ai_judge_enabled = chosen_mode == "live"
        self._config.ai_judge_model = (
            self._ai_judge_model_combo.currentText().strip() or "gemini-3.5-flash"
        )
        if chosen_mode != "off":
            ensure_anomalies_log()
            ensure_scan_history_log()
        self._config.save()

        key_val = self._gemini_key_edit.text().strip()
        key_changed = key_val != get_gemini_api_key()
        if key_changed:
            save_gemini_api_key(key_val)

        self._sync_ui_from_config()
        self._refresh_readiness_panel(self._current_profile, self._current_blueprint)

        warnings: list[str] = []
        if self._verified_gemini_models and self._config.ai.provider == "gemini":
            if self._config.ai.model not in self._verified_gemini_models:
                best = pick_best_replacement(
                    self._config.ai.model, self._verified_gemini_models, for_judge=False
                )
                warnings.append(
                    f"AI Model '{self._config.ai.model}' not in API list (recommended: '{best}')"
                )
            if (
                self._config.ai_judge_enabled
                and self._config.ai_judge_model not in self._verified_gemini_models
            ):
                best_j = pick_best_replacement(
                    self._config.ai_judge_model, self._verified_gemini_models, for_judge=True
                )
                warnings.append(
                    f"AI Judge '{self._config.ai_judge_model}' not in API list (recommended: '{best_j}')"
                )

        if warnings:
            self._settings_feedback.setStyleSheet(f"color: {ACCENT_AMBER};")
            self._settings_feedback.setText("⚠ Saved, but " + "; ".join(warnings) + ".")
        else:
            self._settings_feedback.setStyleSheet(f"color: {ACCENT_GREEN};")
            self._settings_feedback.setText("✓ Settings & API key saved.")

        self.config_updated.emit(self._config)
        if key_changed and key_val:
            self.refresh_gemini_models(api_key=key_val, silent=False)

    def refresh_gemini_models(
        self, api_key: str | None = None, silent: bool = False
    ) -> None:
        """Query Gemini API in a background QThread to populate available models."""
        key = (
            api_key
            if api_key is not None
            else self._resolve_gemini_api_key()
        )
        if not key:
            if not silent:
                self._settings_feedback.setStyleSheet(f"color: {ACCENT_AMBER};")
                self._settings_feedback.setText("⚠ Enter your Gemini API Key first to refresh models.")
            return

        if hasattr(self, "_refresh_models_btn"):
            self._refresh_models_btn.setEnabled(False)
        if not silent:
            self._settings_feedback.setStyleSheet(f"color: {ACCENT_AMBER};")
            self._settings_feedback.setText("Refreshing available Gemini models...")

        worker = _ModelDiscoveryWorker(api_key=key, timeout_seconds=5.0)
        worker.finished_ok.connect(
            lambda models, from_api: self._on_models_discovered(models, from_api, silent=silent)
        )
        worker.failed.connect(lambda err: self._on_models_discovery_failed(err, silent=silent))
        self._track_worker(worker)
        worker.start()

    def _on_models_discovered(
        self, models: list[str], from_api: bool, silent: bool = False
    ) -> None:
        if hasattr(self, "_refresh_models_btn"):
            self._refresh_models_btn.setEnabled(True)
        switches = self.apply_discovered_models(models, from_api=from_api)
        if switches:
            self._settings_feedback.setStyleSheet(f"color: {ACCENT_AMBER};")
            self._settings_feedback.setText(
                "⚠ " + "; ".join(switches) + " — click Save Settings to persist."
            )
        elif not silent:
            if from_api:
                self._settings_feedback.setStyleSheet(f"color: {ACCENT_GREEN};")
                self._settings_feedback.setText(
                    f"✓ Loaded {len(models)} available Gemini models from your API key."
                )
            else:
                self._settings_feedback.setStyleSheet(f"color: {ACCENT_AMBER};")
                self._settings_feedback.setText(
                    "⚠ Could not reach Gemini API — using cached model list."
                )

    def _on_models_discovery_failed(self, err: str, silent: bool = False) -> None:
        if hasattr(self, "_refresh_models_btn"):
            self._refresh_models_btn.setEnabled(True)
        if not silent:
            self._settings_feedback.setStyleSheet(f"color: {ACCENT_RED};")
            self._settings_feedback.setText(f"⚠ Model refresh failed: {err}")

    def _test_gemini_connection(self) -> None:
        key = self._resolve_gemini_api_key()
        if not key:
            self._settings_feedback.setStyleSheet(f"color: {ACCENT_AMBER};")
            self._settings_feedback.setText("⚠ Enter your Gemini API Key first to test connection.")
            return

        primary = self._model_combo.currentText().strip() or self._config.ai.model
        judge = (
            self._ai_judge_model_combo.currentText().strip() or self._config.ai_judge_model
            if str(self._ai_judge_mode_combo.currentData() or "off") != "off"
            else None
        )
        self._test_conn_btn.setEnabled(False)
        self._settings_feedback.setStyleSheet(f"color: {ACCENT_AMBER};")
        target_desc = f"{primary} + Judge ({judge})" if judge else primary
        self._settings_feedback.setText(f"Testing connection to {target_desc}...")

        worker = _ModelConnectionTestWorker(
            api_key=key,
            primary_model=primary,
            judge_model=judge,
        )
        worker.finished_test.connect(self._on_connection_test_done)
        self._track_worker(worker)
        worker.start()

    def _on_connection_test_done(self, all_ok: bool, summary: str) -> None:
        if hasattr(self, "_test_conn_btn"):
            self._test_conn_btn.setEnabled(True)
        self._settings_feedback.setStyleSheet(
            f"color: {ACCENT_GREEN if all_ok else ACCENT_RED};"
        )
        self._settings_feedback.setText(summary)

    def apply_discovered_models(self, models: list[str], from_api: bool = True) -> list[str]:
        """Repopulate AI Model & AI Judge Model dropdowns, preserving or auto-replacing deprecated IDs."""
        if not models:
            return []
        if from_api:
            self._verified_gemini_models = list(models)

        primary_list = rank_models_for_primary(models)
        judge_list = rank_models_for_judge(models)
        cur_primary = self._model_combo.currentText().strip() or self._config.ai.model
        cur_judge = self._ai_judge_model_combo.currentText().strip() or self._config.ai_judge_model

        self._model_combo.blockSignals(True)
        self._model_combo.clear()
        self._model_combo.addItems(primary_list)
        self._model_combo.blockSignals(False)

        self._ai_judge_model_combo.blockSignals(True)
        self._ai_judge_model_combo.clear()
        self._ai_judge_model_combo.addItems(judge_list)
        self._ai_judge_model_combo.blockSignals(False)

        switches: list[str] = []
        if from_api and cur_primary not in models:
            rep = pick_best_replacement(cur_primary, models, for_judge=False) or primary_list[0]
            self._model_combo.setCurrentText(rep)
            switches.append(f"AI Model '{cur_primary}' not available — switched to '{rep}'")
        else:
            self._model_combo.setCurrentText(cur_primary)

        if from_api and cur_judge not in models:
            rep_j = pick_best_replacement(cur_judge, models, for_judge=True) or judge_list[0]
            self._ai_judge_model_combo.setCurrentText(rep_j)
            switches.append(f"AI Judge '{cur_judge}' not available — switched to '{rep_j}'")
        else:
            self._ai_judge_model_combo.setCurrentText(cur_judge)

        return switches

    def _refresh_judge_counters_label(self) -> None:
        if hasattr(self, "_anomalies_count_lbl"):
            pending = getattr(self, "_pending_scans_cache", 0)
            anom = getattr(self, "_anomaly_count_cache", 0)
            self._anomalies_count_lbl.setText(f"Pending scans: {pending}  •  Anomalies: {anom}")

    def update_anomaly_count(self, count: int) -> None:
        self._anomaly_count_cache = count
        self._refresh_judge_counters_label()

    def update_pending_scans_count(self, count: int) -> None:
        self._pending_scans_cache = count
        self._refresh_judge_counters_label()

    def _refresh_readiness_panel(
        self, profile: BuildProfile | None, blueprint: BuildBlueprint | None
    ) -> None:
        if not hasattr(self, "_readiness_layout"):
            return
        while self._readiness_layout.count():
            child = self._readiness_layout.takeAt(0)
            if child is not None:
                w = child.widget()
                if w is not None:
                    w.deleteLater()

        q_state = profile.quest_rewards if (profile is not None and profile.quest_rewards) else None
        q_set = bool(profile is not None and (profile.quest_rewards_set or bool(profile.quest_rewards)))
        q_totals = compute_quest_reward_totals(q_state) if q_set else None
        q_detail = f"{q_totals.active_count}/{q_totals.total_count} configured" if q_totals else ""
        items = compute_profile_readiness(
            config=self._config,
            profile=profile,
            blueprint=blueprint,
            gemini_api_key_set=bool(self._resolve_gemini_api_key()),
            target_node_ids=self._target_node_ids or None,
            quest_rewards_set=q_set,
            quest_rewards_detail=q_detail,
        )
        for item in items:
            row = QWidget()
            r_lay = QHBoxLayout(row)
            r_lay.setContentsMargins(0, 1, 0, 1)
            r_lay.setSpacing(8)

            color = (
                ACCENT_GREEN
                if item.status == "OK"
                else (ACCENT_RED if item.status == "Missing" else ACCENT_AMBER)
            )
            badge = QLabel(f"[{item.status.upper()}]")
            badge.setFixedWidth(74)
            badge.setStyleSheet(f"color: {color}; font-weight: 700; font-size: 10.5px;")
            r_lay.addWidget(badge)

            txt = QLabel(f"<b>{item.label}:</b> <span style='color:#B9AC98;'>{item.detail}</span>")
            txt.setTextFormat(Qt.TextFormat.RichText)
            txt.setWordWrap(True)
            txt.setStyleSheet("font-size: 11px;")
            r_lay.addWidget(txt, 1)

            if item.status != "OK" and item.target_tab_index is not None:
                btn = QPushButton(item.action_label or "Open")
                btn.setFixedHeight(22)
                btn.setStyleSheet("padding: 1px 8px; font-size: 10px;")
                btn.clicked.connect(
                    lambda _checked=False, idx=item.target_tab_index: self._tabs.setCurrentIndex(idx)
                )
                r_lay.addWidget(btn)

            self._readiness_layout.addWidget(row)

    def _open_anomalies_log(self) -> None:
        target = ensure_anomalies_log()
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def _on_add_local_node_clicked(self) -> None:
        raw = self._add_node_edit.text().strip()
        if not raw:
            return
        lookup = load_tree_node_lookup()
        matched_id = 0
        matched_name = ""
        if raw.isdigit():
            nid = int(raw)
            matched_id = nid
            info = lookup.get(nid)
            matched_name = info.name if info else f"Node {nid}"
        else:
            raw_low = raw.lower()
            for info in lookup.values():
                if info.name.lower() == raw_low:
                    matched_id = info.id
                    matched_name = info.name
                    break
        if matched_id > 0:
            self._add_node_edit.clear()
            self.passive_node_added.emit(matched_id, matched_name)

    def _collect_quest_selections(self) -> dict[str, dict[str, object]]:
        out: dict[str, dict[str, object]] = {}
        for rid, (cb, combo, _stats_lbl, _q) in self._quest_widgets.items():
            choice_val = ""
            if combo is not None:
                data = combo.currentData()
                choice_val = str(data).strip() if data else combo.currentText().split(" — ", 1)[0].strip()
            out[rid] = {
                "enabled": cb.isChecked(),
                "choice": choice_val,
            }
        return out

    def _reset_save_quests_btn(self) -> None:
        if hasattr(self, "_quests_save_reset_timer") and self._quests_save_reset_timer.isActive():
            self._quests_save_reset_timer.stop()
        if hasattr(self, "_save_quests_btn"):
            self._save_quests_btn.setText("Save Quests")

    def _update_quests_summary_live(self) -> None:
        self._reset_save_quests_btn()
        selections = self._collect_quest_selections()
        for rid, (cb, _combo, stats_lbl, q_obj) in self._quest_widgets.items():
            choice_val = str(selections.get(rid, {}).get("choice", ""))
            stats_lines = q_obj.stats_for_choice(choice_val)  # type: ignore[attr-defined]
            stats_lbl.setText(" · ".join(stats_lines))
            stats_lbl.setStyleSheet(
                f"color: {'#78C86A' if cb.isChecked() else '#6E665B'}; font-size: 10.5px; border: none;"
            )
        if not hasattr(self, "_quests_summary_lbl"):
            return
        totals = compute_quest_reward_totals(selections)
        self._quests_summary_lbl.setText(format_quest_totals_summary(totals))

    def _refresh_quests_panel(self, profile: BuildProfile | None) -> None:
        if not self._quest_widgets:
            return
        saved = (
            profile.quest_rewards
            if (profile is not None and profile.quest_rewards)
            else default_quest_rewards_state()
        )
        for rid, (cb, combo, _stats_lbl, _q) in self._quest_widgets.items():
            entry = saved.get(rid, {"enabled": True, "choice": ""})
            cb.blockSignals(True)
            cb.setChecked(bool(entry.get("enabled", True)))
            cb.blockSignals(False)
            if combo is not None:
                ch_txt = str(entry.get("choice", "")).strip()
                if ch_txt:
                    combo.blockSignals(True)
                    idx = combo.findData(ch_txt)
                    if idx >= 0:
                        combo.setCurrentIndex(idx)
                    combo.blockSignals(False)
        self._update_quests_summary_live()

    def _on_save_quests_clicked(self) -> None:
        selections = self._collect_quest_selections()
        self.quest_rewards_saved.emit(selections)
        self._update_quests_summary_live()
        if hasattr(self, "_save_quests_btn"):
            self._save_quests_btn.setText("✓ Saved")
        if hasattr(self, "_quests_save_reset_timer"):
            self._quests_save_reset_timer.start(2000)

    def _refresh_local_tree_panel(self, ch: CharacterSummary) -> None:
        if not hasattr(self, "_tree_ver_counter_lbl"):
            return
        tree = ch.passive_tree
        lookup = load_tree_node_lookup()
        names: list[str] = []
        for nid in tree.node_ids:
            info = lookup.get(nid)
            if info is not None:
                resolved_info = info.for_class(ch.char_class)
                col = TEXT_GOLD if resolved_info.kind == "keystone" else TEXT_BODY
                names.append(f'<span style="color:{col};">{resolved_info.name}</span>')
        total = len(tree.node_ids)
        self._tree_ver_counter_lbl.setText(f"Allocated: {total} nodes")
        if names:
            shown = "  ·  ".join(names[:14])
            extra = f"  <span style='color:#988974;'>(+{len(names) - 14} more)</span>" if len(names) > 14 else ""
            self._tree_ver_list_lbl.setText(shown + extra)
        else:
            self._tree_ver_list_lbl.setText(
                "<span style='color:#988974;'>No notable/keystone nodes resolved yet.</span>"
            )

    def _refresh_tree_diff_panel(
        self, ch: CharacterSummary, blueprint: BuildBlueprint | None
    ) -> None:
        if not hasattr(self, "_prog_diff_lbl"):
            return
        cur_ids = list(ch.passive_tree.node_ids)
        target_ids = list(self._target_node_ids)
        if not target_ids and blueprint is not None and blueprint.verified_notables:
            target_ids = [n.id for n in blueprint.verified_notables if n.id > 0]
        if not cur_ids and not target_ids:
            self._last_tree_diff = None
            self._prog_diff_lbl.setText(
                "Sync GGG or import a target build to compare allocated passive nodes."
            )
            return

        diff = compute_tree_diff(cur_ids, target_ids, char_class=ch.char_class)
        self._last_tree_diff = diff
        if hasattr(self, "_kpi_passive_val"):
            pt_total = ch.passive_tree.node_count or len(cur_ids)
            self._kpi_passive_val.setText(str(pt_total))
            ver = ch.passive_tree.tree_version or "—"
            h_short = ch.passive_tree.tree_hash[:8] if ch.passive_tree.tree_hash else "—"
            self._kpi_passive_sub.setText(f"Tree: {ver} · Hash: {h_short}")
            self._kpi_matched_val.setText(str(diff.matched_count))
            n_add_ks, n_add_not, n_add_min = (
                len(diff.to_add.keystones),
                len(diff.to_add.notables),
                diff.to_add.minor_count,
            )
            self._kpi_add_val.setText(str(n_add_ks + n_add_not + n_add_min))
            self._kpi_add_sub.setText(f"{n_add_ks} KS · {n_add_not} Not · {n_add_min} min")
            n_rem_ks, n_rem_not, n_rem_min = (
                len(diff.to_remove.extra_keystones),
                len(diff.to_remove.extra_notables),
                diff.to_remove.extra_minors,
            )
            self._kpi_rem_val.setText(str(n_rem_ks + n_rem_not + n_rem_min))
            self._kpi_rem_sub.setText(f"{n_rem_ks} KS · {n_rem_not} Not · {n_rem_min} min")
        add_ks = ", ".join(n.name for n in diff.to_add.keystones[:3])
        add_not = ", ".join(n.name for n in diff.to_add.notables[:5])
        rem_ks = ", ".join(n.name for n in diff.to_remove.extra_keystones[:3])
        rem_not = ", ".join(n.name for n in diff.to_remove.extra_notables[:5])

        lines = [
            f'<b style="color:{ACCENT_GREEN};">Matched:</b> {diff.matched_count}  •  '
            f'<b style="color:{TEXT_GOLD};">To Add:</b> '
            f'{len(diff.to_add.keystones)} KS, {len(diff.to_add.notables)} Not, {diff.to_add.minor_count} min  •  '
            f'<b style="color:{ACCENT_AMBER};">To Remove:</b> '
            f'{len(diff.to_remove.extra_keystones)} KS, {len(diff.to_remove.extra_notables)} Not, {diff.to_remove.extra_minors} min'
        ]
        if add_ks or add_not:
            lines.append(
                f'<span style="color:#78C86A;"><b>+ Add:</b> '
                f'{", ".join(x for x in (add_ks, add_not) if x)}</span>'
            )
        if rem_ks or rem_not:
            lines.append(
                f'<span style="color:#E0AE4F;"><b>− Extra:</b> '
                f'{", ".join(x for x in (rem_ks, rem_not) if x)}</span>'
            )
        self._prog_diff_lbl.setText("<br/>".join(lines))

    def _start_progression_roadmap(self) -> None:
        if (
            self._current_profile is None
            or self._current_gear is None
            or self._last_tree_diff is None
        ):
            self._prog_roadmap_lbl.setStyleSheet(f"color: {ACCENT_AMBER}; font-size: 10.5px; border: none;")
            self._prog_roadmap_lbl.setText("⚠ Sync your character & target build first.")
            self._prog_roadmap_lbl.show()
            return
        api_key = self._resolve_gemini_api_key()
        if not api_key:
            self._prog_roadmap_lbl.setStyleSheet(f"color: {ACCENT_RED}; font-size: 10.5px; border: none;")
            self._prog_roadmap_lbl.setText("⚠ Configure your Gemini API Key in Settings first.")
            self._prog_roadmap_lbl.show()
            return

        self._roadmap_btn.setEnabled(False)
        self._prog_roadmap_lbl.setStyleSheet(f"color: {ACCENT_AMBER}; font-size: 10.5px; border: none;")
        self._prog_roadmap_lbl.setText("Generating contextualized AI progression roadmap...")
        self._prog_roadmap_lbl.show()

        worker = _ProgressionRoadmapWorker(
            profile=self._current_profile,
            gear=self._current_gear,
            tree_diff=self._last_tree_diff,
            api_key=api_key,
            model=self._config.ai.model,
        )
        worker.finished_ok.connect(self._on_progression_roadmap_ready)
        worker.failed.connect(self._on_progression_roadmap_failed)
        self._track_worker(worker)
        worker.start()

    def _on_progression_roadmap_ready(self, roadmap: ProgressionRoadmap) -> None:
        self._roadmap_btn.setEnabled(True)
        parts: list[str] = []
        if roadmap.summary:
            parts.append(f'<span style="color:{TEXT_BODY};">{roadmap.summary}</span>')
        if roadmap.to_add:
            parts.append(f'<br/><b style="color:{ACCENT_GREEN};">TO ADD (Priority):</b>')
            for a in roadmap.to_add[:6]:
                parts.append(
                    f'<br/>• <b>{a.node}</b> [{a.priority.upper()}] — {a.reason}'
                )
        if roadmap.to_remove:
            parts.append(f'<br/><b style="color:{ACCENT_RED};">TO REMOVE (Respec):</b>')
            for r in roadmap.to_remove[:5]:
                parts.append(f'<br/>• <b>{r.node}</b> — {r.reason}')
        if roadmap.optional:
            parts.append(f'<br/><b style="color:{ACCENT_AMBER};">OPTIONAL / LONG-TERM / TRANSITIONAL:</b>')
            for o in roadmap.optional[:5]:
                parts.append(f'<br/>• <b>{o.node}</b> — {o.reason}')
        self._prog_roadmap_lbl.setStyleSheet(f"color: {TEXT_BODY}; font-size: 10.5px; border: none;")
        self._prog_roadmap_lbl.setText("".join(parts) or "No roadmap changes needed.")
        self._prog_roadmap_lbl.show()

    def _on_progression_roadmap_failed(self, err: str) -> None:
        self._roadmap_btn.setEnabled(True)
        self._prog_roadmap_lbl.setStyleSheet(f"color: {ACCENT_RED}; font-size: 10.5px; border: none;")
        self._prog_roadmap_lbl.setText(f"⚠ Roadmap error: {err}")
        self._prog_roadmap_lbl.show()

    def _on_opacity_changed(self, value: int) -> None:
        op = value / 100.0
        self.setWindowOpacity(op)
        self._config.overlay.window_opacity = op
        self._save_cfg_timer.start()

    # Frameless Dragging

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and event.position().y() <= 44:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.isVisible():
            self._config.overlay.window_width = self.width()
            self._config.overlay.window_height = self.height()
            self._save_cfg_timer.start()

    def nativeEvent(self, eventType, message):
        """Allow native Windows edge/corner resizing on our frameless gothic window (DPI-safe)."""
        if IS_WINDOWS and eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == 0x0084:  # WM_NCHITTEST
                border = 7
                # Use Qt's DPI-aware logical cursor coordinates instead of raw physical lParam pixels
                pt = self.mapFromGlobal(QCursor.pos())
                w, h = self.width(), self.height()

                if 0 <= pt.x() <= w and 0 <= pt.y() <= h:
                    left = pt.x() < border
                    right = pt.x() > w - border
                    top = pt.y() < border
                    bottom = pt.y() > h - border

                    if top and left:
                        return True, 13  # HTTOPLEFT
                    if top and right:
                        return True, 14  # HTTOPRIGHT
                    if bottom and left:
                        return True, 16  # HTBOTTOMLEFT
                    if bottom and right:
                        return True, 17  # HTBOTTOMRIGHT
                    if left:
                        return True, 10  # HTLEFT
                    if right:
                        return True, 11  # HTRIGHT
                    if top:
                        return True, 12  # HTTOP
                    if bottom:
                        return True, 15  # HTBOTTOM
        return super().nativeEvent(eventType, message)
