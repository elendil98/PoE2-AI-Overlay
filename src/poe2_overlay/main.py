"""Main entrypoint for PoE2 AI-Advisor (Phase 2: Build Sync, Equipped Gear, No-Focus Overlay)."""

from __future__ import annotations

import ctypes
import logging
import sys

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from poe2_overlay import __version__
from poe2_overlay.ai.prompts import build_profile_snapshot
from poe2_overlay.config import APP_ICON_PATH, AppConfig, get_gemini_api_key
from poe2_overlay.core.anomalies_log import (
    ScanSnapshotRecord,
    compute_scan_id,
    count_unjudged_scans,
    ensure_anomalies_log,
    ensure_scan_history_log,
    record_scan_snapshot,
)
from poe2_overlay.core.evaluator import ItemEvaluator
from poe2_overlay.core.item_parser import parse_poe2_item
from poe2_overlay.core.local_rules import RULES_VERSION
from poe2_overlay.core.logging_setup import QtLogBridge, setup_logging
from poe2_overlay.core.models import (
    BuildBlueprint,
    EvalResult,
    ItemRarity,
    ParsedItem,
    Verdict,
)
from poe2_overlay.sync.gear_manager import GearManager
from poe2_overlay.sync.log_watcher import ClientLogWatcher
from poe2_overlay.sync.pob_importer import BuildImportResult
from poe2_overlay.sync.vendor_search import generate_vendor_search
from poe2_overlay.ui.hud_panel import SideHudPanel
from poe2_overlay.ui.main_window import AdvisorMainWindow
from poe2_overlay.ui.popup_widget import ItemPopupWidget
from poe2_overlay.ui.workers import AIJudgeQueueWorker, AIJudgeTask
from poe2_overlay.win32.clipboard import ClipboardMonitor
from poe2_overlay.win32.hotkeys import GlobalHotkeyManager, send_ctrl_c
from poe2_overlay.win32.window_utils import is_poe2_foreground

SINGLE_INSTANCE_KEY = "PoE2_AI_Advisor_SingleInstance_v1"
logger = logging.getLogger("poe2_overlay.app")


def _load_app_icon() -> QIcon:
    if APP_ICON_PATH.exists():
        icon = QIcon(str(APP_ICON_PATH))
        if not icon.isNull():
            return icon
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor("#1B1612"))
    painter.setPen(QColor("#9E7E4E"))
    painter.drawRoundedRect(4, 4, 56, 56, 10, 10)
    painter.setPen(QColor("#E5CCA0"))
    painter.setFont(QFont("Georgia", 22, QFont.Weight.Bold))
    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, "P2")
    painter.end()
    return QIcon(pixmap)


class _AIEvalWorker(QThread):
    completed = Signal(object, object, object)  # (ParsedItem, EvalResult, target_slot)

    def __init__(
        self,
        evaluator: ItemEvaluator,
        item: ParsedItem,
        target_slot: str | None,
        fallback_result: EvalResult,
    ) -> None:
        super().__init__()
        self._evaluator = evaluator
        self._item = item
        self._target_slot = target_slot
        self._fallback = fallback_result

    def run(self) -> None:
        final_result = self._evaluator.evaluate_ai(
            item=self._item,
            target_slot=self._target_slot,
            fallback_result=self._fallback,
        )
        self.completed.emit(self._item, final_result, self._target_slot)


class _CraftAdviceWorker(QThread):
    completed = Signal(object, object)  # (ParsedItem, EvalResult)

    def __init__(
        self,
        evaluator: ItemEvaluator,
        item: ParsedItem,
        slot_name: str | None,
        fallback_result: EvalResult,
    ) -> None:
        super().__init__()
        self._evaluator = evaluator
        self._item = item
        self._slot_name = slot_name
        self._fallback = fallback_result

    def run(self) -> None:
        final_result = self._evaluator.advise_craft_ai(
            item=self._item,
            slot_name=self._slot_name,
            fallback_result=self._fallback,
        )
        self.completed.emit(self._item, final_result)


class OverlayApp:
    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._active_workers: set[QThread] = set()
        self._judged_keys: set[tuple[str, str]] = set()
        self._judge_queue: AIJudgeQueueWorker | None = None
        self.log_bridge = QtLogBridge()
        setup_logging(self.log_bridge)
        if self._effective_judge_mode() != "off":
            ensure_anomalies_log()
            ensure_scan_history_log()

        self.gear_manager = GearManager(active_profile=config.active_profile)
        self.evaluator = ItemEvaluator(config, self.gear_manager)

        self.popup = ItemPopupWidget(
            config.overlay, equip_hotkey=config.hotkeys.mark_equipped
        )
        self.popup.equip_requested.connect(self._on_equip_item)
        self.popup.craft_advice_requested.connect(self._on_craft_advice_requested)

        self.hud = SideHudPanel(config.overlay)
        self.hud.sync_requested.connect(self._open_sync_tab)
        self.hud.vendor_regex_requested.connect(self._on_copy_smart_vendor_regex)

        self.main_window = AdvisorMainWindow(config)
        self.log_bridge.log_emitted.connect(self.main_window.append_log)
        self.main_window.config_updated.connect(self._on_config_updated)
        self.main_window.toggle_hud_requested.connect(self.hud.toggle_no_focus)
        self.main_window.build_imported.connect(self._on_build_imported)
        self.main_window.build_focus_updated.connect(self._on_build_focus_updated)
        self.main_window.slot_clear_requested.connect(self._on_clear_slot)
        self.main_window.profile_switched.connect(self._on_profile_switched)
        self.main_window.profile_created.connect(self._on_profile_created)
        self.main_window.profile_renamed.connect(self._on_profile_renamed)
        self.main_window.profile_deleted.connect(self._on_profile_deleted)
        self.main_window.blueprint_synthesized.connect(self._on_blueprint_synthesized)
        self.main_window.passive_node_added.connect(self._on_passive_node_added)
        self.main_window.quest_rewards_saved.connect(self._on_quest_rewards_saved)
        self.main_window.poeninja_url_saved.connect(self._on_poeninja_url_saved)

        self._refresh_all_views()

        self.clipboard_monitor = ClipboardMonitor(
            allowed_process_names=config.poe2_process_names,
            dev_mode=config.dev_mode,
        )
        self.clipboard_monitor.item_copied.connect(self._on_item_copied)
        self.clipboard_monitor.start()

        self.hotkey_manager = GlobalHotkeyManager()
        self.hotkey_manager.hotkey_triggered.connect(self._on_hotkey)
        self._apply_hotkeys()

        self.log_watcher = ClientLogWatcher(saved_path=config.poe2_log_path)
        self.log_watcher.level_updated.connect(self._on_live_level_updated)
        self.log_watcher.zone_changed.connect(self._on_live_zone_changed)
        self.log_watcher.player_died.connect(self._on_live_player_died)
        self.log_watcher.start()
        self._sync_live_zone_ui()

        self._setup_tray()

        if config.overlay.open_window_on_startup:
            self.main_window.show()

    def _apply_hotkeys(self) -> None:
        hk = self.config.hotkeys
        results = self.hotkey_manager.register_all(
            {
                "inspect_item": hk.inspect_item,
                "mark_equipped": hk.mark_equipped,
                "toggle_window": hk.toggle_window,
                "sync_build": hk.sync_build,
                "toggle_hud": hk.toggle_hud,
            }
        )
        self.main_window.set_hotkey_status(results)

    def _refresh_all_views(self) -> None:
        goals = self.gear_manager.get_upgrade_goals(limit=3)
        self.main_window.refresh_profiles(
            self.gear_manager.list_profiles(), self.gear_manager.active_profile
        )
        self.main_window.refresh_build_view(
            self.gear_manager.profile,
            self.gear_manager.gear,
            blueprint=self.gear_manager.blueprint,
            upgrade_goals=goals,
        )
        st = self.log_watcher.state if hasattr(self, "log_watcher") else None
        zone_txt = ""
        if st and st.log_path is not None and st.current_zone:
            lvl_part = f" (Lvl {st.area_level})" if st.area_level > 0 else ""
            d_part = f" · Deaths: {st.deaths_in_zone}" if st.deaths_in_zone > 0 else ""
            zone_txt = f"Zone: {st.current_zone}{lvl_part}{d_part}"
        self.hud.refresh(
            profile=self.gear_manager.profile,
            gear=self.gear_manager.gear,
            recent_items=self.evaluator.cache.get_recent(8),
            zero_token_hits=self.evaluator.session_zero_token_hits,
            ai_calls=self.evaluator.session_ai_calls,
            session_tokens=self.evaluator.session_tokens_used,
            upgrade_goals=goals,
            zone_text=zone_txt,
        )

    def _sync_live_zone_ui(self) -> None:
        st = self.log_watcher.state
        self.main_window.update_live_zone(
            zone=st.current_zone,
            area_level=st.area_level,
            deaths_in_zone=st.deaths_in_zone,
            log_detected=st.log_path is not None,
        )

    def _on_live_level_updated(self, char_name: str, char_class: str, level: int) -> None:
        logger.info("Client.txt level-up: %s (%s) -> Level %d", char_name, char_class, level)
        if self.gear_manager.profile is not None and level > self.gear_manager.profile.character.level:
            self.gear_manager.profile.character.level = level
            self.gear_manager.recalculate_live_stats()
            self.gear_manager.save()
        self._sync_live_zone_ui()
        self._refresh_all_views()

    def _on_live_zone_changed(self, area_name: str, area_level: int) -> None:
        logger.info("Client.txt zone: %s (Area Lvl %d)", area_name, area_level)
        self._sync_live_zone_ui()
        self._refresh_all_views()

    def _on_live_player_died(self, area_name: str, deaths_in_zone: int) -> None:
        logger.info("Client.txt death in %s (deaths here: %d)", area_name, deaths_in_zone)
        self._sync_live_zone_ui()
        self._refresh_all_views()

    def _on_copy_smart_vendor_regex(self) -> None:
        regex = generate_vendor_search(self.gear_manager.profile, self.gear_manager.gear, preset="smart")
        app = QApplication.instance()
        if isinstance(app, QApplication) and regex:
            app.clipboard().setText(regex)
            logger.info("Copied Smart Vendor Regex (%d/50 chars): %s", len(regex), regex)

    def _open_sync_tab(self) -> None:
        self.main_window.focus_gear_tab()

    def _setup_tray(self) -> None:
        app_icon = _load_app_icon()
        app = QApplication.instance()
        if isinstance(app, QApplication):
            app.setWindowIcon(app_icon)
        self.main_window.setWindowIcon(app_icon)

        self.tray = QSystemTrayIcon(app_icon)
        self.tray.setToolTip(f"PoE2 AI-Overlay v{__version__}")
        self.tray.activated.connect(self._on_tray_activated)

        menu = QMenu()

        header = QAction(f"PoE2 AI-Overlay v{__version__}", menu)
        header.setEnabled(False)
        menu.addAction(header)
        menu.addSeparator()

        open_action = QAction("Open Advisor Window", menu)
        open_action.triggered.connect(self._show_main_window)
        menu.addAction(open_action)

        hud_action = QAction("Toggle Side HUD", menu)
        hud_action.triggered.connect(self.hud.toggle_no_focus)
        menu.addAction(hud_action)

        menu.addSeparator()
        quit_action = QAction("Quit", menu)
        quit_action.triggered.connect(self._quit)
        menu.addAction(quit_action)

        self.tray.setContextMenu(menu)
        self.tray.show()
        logger.info(
            "PoE2 AI-Overlay v%s armed (profile=%s, ai=%s/%s, inspect=%s, equip=%s, hud=%s)",
            __version__,
            self.gear_manager.active_profile,
            self.config.ai.provider,
            self.config.ai.model,
            self.config.hotkeys.inspect_item,
            self.config.hotkeys.mark_equipped,
            self.config.hotkeys.toggle_hud,
        )

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._toggle_main_window()

    def _show_main_window(self) -> None:
        self.main_window.show()
        self.main_window.raise_()
        self.main_window.activateWindow()

    def _toggle_main_window(self) -> None:
        if self.main_window.isVisible():
            self.main_window.hide()
        else:
            self._show_main_window()

    def _on_config_updated(self, new_config: AppConfig) -> None:
        prev_judge_model = self.config.ai_judge_model
        self.config = new_config
        if (
            self._judge_queue is not None
            and self._judge_queue.is_paused
            and new_config.ai_judge_model != prev_judge_model
        ):
            self._judge_queue.resume()
            logger.info("AI Judge resumed with model '%s'", new_config.ai_judge_model)
        self.evaluator.update_config(new_config)
        self.clipboard_monitor.set_dev_mode(new_config.dev_mode)
        self.popup.update_config(
            new_config.overlay, equip_hotkey=new_config.hotkeys.mark_equipped
        )
        self.log_watcher.stop()
        self.log_watcher.start(saved_path=new_config.poe2_log_path)
        self._sync_live_zone_ui()
        self._apply_hotkeys()

    def _on_build_imported(self, imported: BuildImportResult) -> None:
        # Never block the Qt UI thread with a synchronous Gemini call; local heuristic import is <5ms
        # and users synthesize AI blueprints off-thread via Build & Guides!
        self.gear_manager.import_build(imported, gemini_api_key="")
        self._refresh_all_views()

    def _on_build_focus_updated(self, archetype: str, active_skills: list[str]) -> None:
        if self.gear_manager.profile is None:
            return
        if archetype:
            self.gear_manager.profile.character.archetype = archetype
        self.gear_manager.profile.character.skills = active_skills
        if self.gear_manager.blueprint is not None:
            self.gear_manager.blueprint.core_skills = list(active_skills)
        self.gear_manager.recalculate_live_stats()
        self.gear_manager.save()
        self._refresh_all_views()

    def _on_equip_item(
        self,
        item: ParsedItem,
        slot_override: str | None = None,
    ) -> None:
        try:
            slot_name, _profile = self.gear_manager.equip_item(
                item, slot_override=slot_override
            )
            logger.info("Equipped '%s' -> %s", item.display_title, slot_name)
            self.popup.show_equip_confirmation(slot_name)
            self._refresh_all_views()
        except ValueError as exc:
            logger.warning("Equip skipped for '%s': %s", item.display_title, exc)

    def _on_blueprint_synthesized(self, blueprint: BuildBlueprint) -> None:
        self.gear_manager.apply_blueprint(blueprint)
        self._refresh_all_views()

    def _on_passive_node_added(self, node_id: int, name: str) -> None:
        self.gear_manager.add_passive_node(node_id)
        logger.info("Added local passive node '%s' (#%d)", name, node_id)
        self._refresh_all_views()

    def _on_quest_rewards_saved(self, selections: dict[str, dict[str, object]]) -> None:
        if self.gear_manager.profile is None:
            return
        self.gear_manager.profile.quest_rewards = selections
        self.gear_manager.profile.quest_rewards_set = True
        self.gear_manager.save()
        logger.info("Saved %d Quest Rewards selections for profile '%s'", len(selections), self.gear_manager.active_profile)
        self._refresh_all_views()

    def _on_poeninja_url_saved(self, url: str) -> None:
        if self.gear_manager.profile is None:
            return
        self.gear_manager.profile.poeninja_url = url.strip()
        self.gear_manager.save()
        logger.info("Saved poe.ninja URL for profile '%s'", self.gear_manager.active_profile)

    def _on_clear_slot(self, slot_name: str) -> None:
        self.gear_manager.clear_slot(slot_name)
        self._refresh_all_views()

    def _on_profile_switched(self, profile_name: str) -> None:
        active = self.gear_manager.switch_profile(profile_name)
        self.config.active_profile = active
        self.config.save()
        self._refresh_all_views()

    def _on_profile_created(self, profile_name: str) -> None:
        active = self.gear_manager.create_profile(profile_name)
        self.config.active_profile = active
        self.config.save()
        self._refresh_all_views()

    def _on_profile_renamed(self, old_name: str, new_name: str) -> None:
        try:
            active = self.gear_manager.rename_profile(old_name, new_name)
            self.config.active_profile = active
            self.config.save()
            self._refresh_all_views()
        except (FileExistsError, ValueError) as exc:
            self.main_window.show_warning("Rename Profile", str(exc))

    def _on_profile_deleted(self, profile_name: str) -> None:
        try:
            active = self.gear_manager.delete_profile(profile_name)
            self.config.active_profile = active
            self.config.save()
            self._refresh_all_views()
        except ValueError:
            pass

    def _on_hotkey(self, action: str) -> None:
        if action == "inspect_item":
            if self.config.dev_mode or is_poe2_foreground(self.config.poe2_process_names):
                send_ctrl_c()
        elif action == "mark_equipped":
            if self.popup.current_item is not None:
                if self.popup.current_verdict == Verdict.EQUIPPED:
                    self._on_craft_advice_requested(self.popup.current_item)
                else:
                    self._on_equip_item(self.popup.current_item)
        elif action == "toggle_window":
            self._toggle_main_window()
        elif action == "sync_build":
            self.main_window.focus_gear_tab()
        elif action == "toggle_hud":
            logger.info("Toggled Side HUD")
            self._refresh_all_views()
            self.hud.toggle_no_focus()

    def _cleanup_worker(self, worker: QThread) -> None:
        self._active_workers.discard(worker)
        worker.deleteLater()

    def _on_item_copied(self, raw_text: str) -> None:
        item = parse_poe2_item(raw_text)
        if item is None:
            return

        logger.info(
            "Scan: %s (%s, %s, iLvl %d)",
            item.display_title,
            item.rarity.value,
            item.item_class,
            item.item_level,
        )
        outcome = self.evaluator.evaluate_fast(item)
        if not outcome.needs_ai:
            logger.info(
                "Fast result [%s]: %s — %s",
                outcome.result.source,
                outcome.result.verdict.value,
                outcome.result.summary,
            )
            self.popup.show_item(item, outcome.result)
            self._refresh_all_views()
            self._maybe_start_ai_judge(item, outcome.result, outcome.target_slot)
            return

        # Show instant non-blocking "Analyzing..." state while Tier 2 AI runs in background
        loading_result = EvalResult(
            verdict=Verdict.INFO,
            summary=f"Analyzing trade-offs with {self.config.ai.provider.capitalize()} AI...",
            trade_hint=outcome.result.trade_hint,
            source=f"ai:{self.config.ai.provider}",
            score=outcome.result.score,
            tokens_used=0,
        )
        self.popup.show_item(item, loading_result)

        logger.info(
            "Tier 2 AI started (%s/%s, active_workers=%d) for %s...",
            self.config.ai.provider,
            self.config.ai.model,
            len(self._active_workers) + 1,
            item.display_title,
        )
        worker = _AIEvalWorker(
            evaluator=self.evaluator,
            item=item,
            target_slot=outcome.target_slot,
            fallback_result=outcome.result,
        )
        worker.completed.connect(self._on_ai_eval_completed)
        worker.finished.connect(lambda w=worker: self._cleanup_worker(w))
        self._active_workers.add(worker)
        worker.start()

    def _on_ai_eval_completed(
        self, item: ParsedItem, result: EvalResult, target_slot: str | None = None
    ) -> None:
        logger.info(
            "AI result [%s, %d tok]: %s — %s",
            result.source,
            result.tokens_used,
            result.verdict.value,
            result.summary,
        )
        if self.popup.current_item and self.popup.current_item.item_hash == item.item_hash:
            self.popup.show_item(item, result)
        self._refresh_all_views()
        self._maybe_start_ai_judge(item, result, target_slot)

    def _effective_judge_mode(self) -> str:
        if self.config.ai_judge_mode in ("recorder", "live"):
            return self.config.ai_judge_mode
        return "live" if self.config.ai_judge_enabled else "off"

    def _maybe_start_ai_judge(
        self,
        item: ParsedItem,
        result: EvalResult,
        target_slot: str | None,
    ) -> None:
        """Record non-trivial evaluations to scan_history.jsonl and optionally queue Live AI Judge."""
        mode = self._effective_judge_mode()
        if mode == "off":
            return
        profile = self.gear_manager.profile
        if profile is None:
            return
        if item.unidentified or item.rarity in (
            ItemRarity.CURRENCY,
            ItemRarity.GEM,
            ItemRarity.QUEST,
        ):
            return
        if result.verdict in (Verdict.EQUIPPED, Verdict.INFO):
            return

        # Quota & signal filter: record/judge only non-trivial evaluations
        # (1) Any Tier 2 AI decision, (2) build-compatible Rare/Unique, (3) Magic promoted to CRAFT
        is_tier2_ai = result.source.startswith("ai:")
        is_compat_rare_unique = (
            item.rarity in (ItemRarity.RARE, ItemRarity.UNIQUE) and target_slot is not None
        )
        is_magic_craft = item.rarity == ItemRarity.MAGIC and result.verdict == Verdict.CRAFT
        if not (is_tier2_ai or is_compat_rare_unique or is_magic_craft):
            return

        equipped_slot = self.gear_manager.gear.slots.get(target_slot) if target_slot else None
        raw_txt = (item.raw_text or "").strip() or item.display_title
        eq_txt: str | None = None
        if equipped_slot is not None:
            eq_txt = (equipped_slot.item.raw_text or "").strip() or (
                f"{equipped_slot.item.display_title} ({equipped_slot.item.item_class})"
            )

        # Always record to Flight Recorder (0 tokens, deduplicated by scan_id)
        eval_source = "ai" if is_tier2_ai else "local"
        snap = ScanSnapshotRecord(
            scan_id=compute_scan_id(raw_txt, eq_txt, RULES_VERSION),
            rules_version=RULES_VERSION,
            primary_model=self.config.ai.model,
            eval_source=eval_source,
            target_slot=target_slot,
            raw_item_text=raw_txt,
            equipped_item_text=eq_txt,
            profile_snapshot=build_profile_snapshot(profile),
            tool_verdict=result.verdict.value,
            tool_badge=result.comparison_badge,
            tool_reason=result.summary,
            judged_by=None,
        )
        if record_scan_snapshot(snap):
            self.main_window.update_pending_scans_count(count_unjudged_scans())

        # In Offline Recorder mode, stop here (0 API calls during gameplay!)
        if mode != "live":
            return
        if self._judge_queue is not None and self._judge_queue.is_paused:
            return
        api_key = get_gemini_api_key()
        if not api_key:
            return
        # Deduplicate within the same session/profile state so repeated F5 scans don't spam the Judge
        judge_key = (item.item_hash, profile.profile_hash)
        if judge_key in self._judged_keys:
            return
        self._judged_keys.add(judge_key)

        if self._judge_queue is None:
            self._judge_queue = AIJudgeQueueWorker()
            self._judge_queue.anomaly_logged.connect(self.main_window.update_anomaly_count)
            self._judge_queue.start()
        elif not self._judge_queue.isRunning():
            self._judge_queue.start()

        self._judge_queue.enqueue(
            AIJudgeTask(
                item=item,
                equipped_slot=equipped_slot,
                profile=profile,
                result=result,
                target_slot=target_slot,
                api_key=api_key,
                primary_model=self.config.ai.model,
                judge_model=self.config.ai_judge_model,
            )
        )

    def _on_craft_advice_requested(self, item: ParsedItem) -> None:
        logger.info("Craft Advice [F6] requested for equipped item: %s", item.display_title)
        outcome = self.evaluator.advise_craft_fast(item)
        if not outcome.needs_ai:
            logger.info(
                "Craft Advice [%s]: %s — %s",
                outcome.result.source,
                outcome.result.comparison_badge or outcome.result.verdict.value,
                outcome.result.summary,
            )
            self.popup.show_item(item, outcome.result)
            self._refresh_all_views()
            self._maybe_start_ai_judge(item, outcome.result, outcome.target_slot)
            return

        loading_result = EvalResult(
            verdict=Verdict.CRAFT,
            comparison_badge=outcome.result.comparison_badge or "CRAFT ADVICE",
            summary=f"Analyzing crafting options (Augment / Exalt / Chaos / Runes) with {self.config.ai.provider.capitalize()} AI...",
            trade_hint=outcome.result.trade_hint,
            source=f"ai:{self.config.ai.provider}",
            tokens_used=0,
        )
        self.popup.show_item(item, loading_result)

        worker = _CraftAdviceWorker(
            evaluator=self.evaluator,
            item=item,
            slot_name=outcome.target_slot,
            fallback_result=outcome.result,
        )
        worker.completed.connect(self._on_ai_eval_completed)
        worker.finished.connect(lambda w=worker: self._cleanup_worker(w))
        self._active_workers.add(worker)
        worker.start()

    def _quit(self) -> None:
        logger.info("Shutting down PoE2 AI-Advisor...")
        self.hotkey_manager.unregister_all()
        self.clipboard_monitor.stop()
        self.log_watcher.stop()
        if self._judge_queue is not None:
            self._judge_queue.stop()
            if self._judge_queue.isRunning():
                self._judge_queue.wait(800)
        for worker in list(self._active_workers):
            if worker.isRunning():
                worker.wait(500)
        self.main_window.wait_for_workers(500)
        self.popup.close()
        self.hud.close()
        self.main_window.close()
        self.tray.hide()
        app = QApplication.instance()
        if app is not None:
            app.quit()


def main() -> int:
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "PoE2.AIAdvisor.Overlay.1"
            )
        except Exception:
            pass

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("PoE2 AI-Overlay")
    app.setWindowIcon(_load_app_icon())

    # Single-instance guard: if already running, bring the existing window to front and exit
    probe = QLocalSocket()
    probe.connectToServer(SINGLE_INSTANCE_KEY)
    if probe.waitForConnected(250):
        probe.write(b"SHOW")
        probe.waitForBytesWritten(250)
        probe.disconnectFromServer()
        return 0

    QLocalServer.removeServer(SINGLE_INSTANCE_KEY)
    ipc_server = QLocalServer(app)
    ipc_server.listen(SINGLE_INSTANCE_KEY)

    config = AppConfig.load()
    controller = OverlayApp(config)

    def _on_second_instance() -> None:
        conn = ipc_server.nextPendingConnection()
        if conn is not None:
            conn.waitForReadyRead(200)
            conn.close()
        controller._show_main_window()

    ipc_server.newConnection.connect(_on_second_instance)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
