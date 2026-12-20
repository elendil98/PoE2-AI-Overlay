"""Background QThread workers for non-blocking PoB2 import, build search, blueprint synthesis, tree DB sync & AI Judge."""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QThread, Signal

from poe2_overlay.ai.base import AIJudgeResponse
from poe2_overlay.ai.gemini_provider import (
    fetch_available_gemini_models,
    ping_gemini_model,
    run_gemini_judge,
)
from poe2_overlay.ai.prompts import (
    JUDGE_SYSTEM_PROMPT,
    build_judge_payload,
    build_profile_snapshot,
)
from poe2_overlay.config import ANOMALIES_LOG_PATH
from poe2_overlay.core.anomalies_log import AnomalyRecord, append_anomaly
from poe2_overlay.core.local_rules import RULES_VERSION
from poe2_overlay.core.models import (
    BuildProfile,
    BuildTraits,
    CharacterSummary,
    EquippedGearState,
    EquippedSlotItem,
    EvalResult,
    GuidanceMode,
    ParsedItem,
    ReferenceBuild,
)
from poe2_overlay.ggg_client import (
    CharacterSnapshot,
    GGGPublicClient,
)
from poe2_overlay.passive_resolver import ResolvedPassives, resolve_passives
from poe2_overlay.sync.build_advisor import (
    generate_progression_roadmap,
    search_similar_builds,
    synthesize_blueprint,
)
from poe2_overlay.tree_diff import PassiveTreeDiff
from poe2_overlay.sync.passive_tree_db import sync_passive_tree_db
from poe2_overlay.sync.pob_importer import import_from_pob_input
from poe2_overlay.sync.poeninja_client import import_from_poeninja, is_poeninja_url

logger = logging.getLogger("poe2_overlay.workers")

JudgeCallable = Callable[[str, str, str, str], tuple[AIJudgeResponse, int]]
PingCallable = Callable[[str, str], tuple[bool, int, str]]


class BuildImportWorker(QThread):
    finished_ok = Signal(object)  # BuildImportResult
    failed = Signal(str)

    def __init__(self, raw_input: str) -> None:
        super().__init__()
        self._raw_input = raw_input

    def run(self) -> None:
        try:
            if is_poeninja_url(self._raw_input):
                result = import_from_poeninja(self._raw_input)
            else:
                result = import_from_pob_input(self._raw_input)
            self.finished_ok.emit(result)
        except Exception as exc:
            self.failed.emit(str(exc))


class BuildSearchWorker(QThread):
    finished_ok = Signal(list)  # list[ReferenceBuild]
    failed = Signal(str)

    def __init__(
        self,
        char_class: str,
        ascendancy: str,
        core_skills: list[str],
        api_key: str,
        model: str,
    ) -> None:
        super().__init__()
        self._char_class = char_class
        self._ascendancy = ascendancy
        self._core_skills = core_skills
        self._api_key = api_key
        self._model = model

    def run(self) -> None:
        try:
            builds = search_similar_builds(
                char_class=self._char_class,
                ascendancy=self._ascendancy,
                core_skills=self._core_skills,
                api_key=self._api_key,
                model=self._model,
            )
            self.finished_ok.emit(builds)
        except Exception as exc:
            self.failed.emit(str(exc))


class BlueprintSynthWorker(QThread):
    finished_ok = Signal(object)  # BuildBlueprint
    failed = Signal(str)

    def __init__(
        self,
        mode: GuidanceMode,
        core_skills: list[str],
        refs: list[ReferenceBuild],
        character: CharacterSummary | None,
        api_key: str,
        model: str,
        user_traits: BuildTraits | None = None,
    ) -> None:
        super().__init__()
        self._mode = mode
        self._core_skills = core_skills
        self._refs = refs
        self._character = character
        self._api_key = api_key
        self._model = model
        self._user_traits = user_traits

    def run(self) -> None:
        try:
            bp = synthesize_blueprint(
                mode=self._mode,
                core_skills=self._core_skills,
                reference_builds=self._refs,
                character=self._character,
                api_key=self._api_key,
                model=self._model,
                user_traits=self._user_traits,
            )
            self.finished_ok.emit(bp)
        except Exception as exc:
            self.failed.emit(str(exc))


class TreeDbSyncWorker(QThread):
    finished_ok = Signal(str, int)  # (tree_version, notable_count)
    failed = Signal(str)

    def run(self) -> None:
        try:
            db = sync_passive_tree_db()
            self.finished_ok.emit(db.tree_version, len(db.notables))
        except Exception as exc:
            self.failed.emit(str(exc))


class GGGSyncWorker(QThread):
    """Non-blocking background worker fetching public GGG snapshot & resolving Keystones."""

    finished_ok = Signal(object, object, bool)  # (CharacterSnapshot, ResolvedPassives, from_cache)
    failed = Signal(str)

    def __init__(
        self,
        client: GGGPublicClient,
        account_name: str,
        character_name: str,
        *,
        realm: str = "poe2",
        force: bool = False,
    ) -> None:
        super().__init__()
        self._client = client
        self._account_name = account_name
        self._character_name = character_name
        self._realm = realm
        self._force = force

    def run(self) -> None:
        try:
            snapshot, from_cache = self._client.fetch_character_snapshot(
                self._account_name,
                self._character_name,
                realm=self._realm,
                force=self._force,
            )
            assert isinstance(snapshot, CharacterSnapshot)
            resolved: ResolvedPassives = resolve_passives(
                snapshot.passive_hashes,
                snapshot.jewels,
            )
            self.finished_ok.emit(snapshot, resolved, from_cache)
        except Exception as exc:
            self.failed.emit(str(exc))


class ProgressionRoadmapWorker(QThread):
    """Non-blocking background worker generating TO ADD / TO REMOVE / OPTIONAL roadmap via Gemini."""

    finished_ok = Signal(object)  # ProgressionRoadmap
    failed = Signal(str)

    def __init__(
        self,
        *,
        profile: BuildProfile,
        gear: EquippedGearState,
        tree_diff: PassiveTreeDiff,
        api_key: str,
        model: str,
    ) -> None:
        super().__init__()
        self._profile = profile
        self._gear = gear
        self._tree_diff = tree_diff
        self._api_key = api_key
        self._model = model

    def run(self) -> None:
        try:
            roadmap = generate_progression_roadmap(
                profile=self._profile,
                gear=self._gear,
                tree_diff=self._tree_diff,
                api_key=self._api_key,
                model=self._model,
            )
            self.finished_ok.emit(roadmap)
        except Exception as exc:
            self.failed.emit(str(exc))


class AIJudgeWorker(QThread):
    """Silent background LLM-as-a-Judge worker — never blocks F5, never touches SQLite cache."""

    anomaly_logged = Signal(int)  # Total anomaly count after logging a disagreement
    judge_done = Signal(bool)  # agrees_with_tool

    def __init__(
        self,
        item: ParsedItem,
        equipped_slot: Optional[EquippedSlotItem],
        profile: BuildProfile,
        result: EvalResult,
        target_slot: Optional[str],
        api_key: str,
        primary_model: str,
        judge_model: str,
        log_path: Path = ANOMALIES_LOG_PATH,
        judge_fn: Optional[JudgeCallable] = None,
    ) -> None:
        super().__init__()
        self._item = item
        self._equipped_slot = equipped_slot
        self._profile = profile
        self._result = result
        self._target_slot = target_slot
        self._api_key = api_key
        self._primary_model = primary_model
        self._judge_model = judge_model
        self._log_path = log_path
        self._judge_fn = judge_fn

    def run(self) -> None:
        t0 = time.monotonic()
        try:
            eval_source = "ai" if self._result.source.startswith("ai:") else "local"
            payload_json = build_judge_payload(
                item=self._item,
                equipped_slot=self._equipped_slot,
                profile=self._profile,
                tool_verdict=self._result.verdict.value,
                tool_badge=self._result.comparison_badge,
                tool_reason=self._result.summary,
                eval_source=eval_source,
                target_slot=self._target_slot,
            )
            if self._judge_fn is not None:
                verdict_obj, tokens = self._judge_fn(
                    self._api_key, self._judge_model, JUDGE_SYSTEM_PROMPT, payload_json
                )
            else:
                verdict_obj, tokens = run_gemini_judge(
                    api_key=self._api_key,
                    model=self._judge_model,
                    system_prompt=JUDGE_SYSTEM_PROMPT,
                    user_payload_json=payload_json,
                    timeout_seconds=60.0,
                )

            elapsed_ms = int((time.monotonic() - t0) * 1000)
            if verdict_obj.agrees_with_tool:
                logger.info(
                    "AI Judge done (%s) in %dms (%d tok) on '%s': AGREE — confirmed %s",
                    self._judge_model,
                    elapsed_ms,
                    tokens,
                    self._item.display_title,
                    self._result.verdict.value,
                )
            else:
                eq_text: Optional[str] = None
                if self._equipped_slot is not None:
                    eq_text = (self._equipped_slot.item.raw_text or "").strip() or (
                        f"{self._equipped_slot.item.display_title} ({self._equipped_slot.item.item_class})"
                    )
                record = AnomalyRecord(
                    rules_version=RULES_VERSION,
                    primary_model=self._primary_model,
                    judge_model=self._judge_model,
                    eval_source=eval_source,
                    raw_item_text=(self._item.raw_text or "").strip() or self._item.display_title,
                    equipped_item_text=eq_text,
                    profile_snapshot=build_profile_snapshot(self._profile),
                    tool_verdict=self._result.verdict.value,
                    tool_badge=self._result.comparison_badge,
                    tool_reason=self._result.summary,
                    expected_verdict=verdict_obj.expected_verdict,
                    severity=verdict_obj.severity,
                    disagreement_reason=verdict_obj.disagreement_reason,
                    suspected_root_cause=verdict_obj.suspected_root_cause,
                )
                total = append_anomaly(record, log_path=self._log_path)
                logger.warning(
                    "AI Judge done (%s) in %dms (%d tok) on '%s': DISAGREE [%s] -> logged anomaly #%d "
                    "(tool=%s vs expected=%s | cause=%s | %s)",
                    self._judge_model,
                    elapsed_ms,
                    tokens,
                    self._item.display_title,
                    verdict_obj.severity,
                    total,
                    self._result.verdict.value,
                    verdict_obj.expected_verdict,
                    verdict_obj.suspected_root_cause,
                    verdict_obj.disagreement_reason,
                )
                self.anomaly_logged.emit(total)
            self.judge_done.emit(verdict_obj.agrees_with_tool)
        except Exception as exc:
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            logger.warning(
                "AI Judge error (%s, %dms) on '%s': %s: %s",
                self._judge_model,
                elapsed_ms,
                self._item.display_title,
                type(exc).__name__,
                exc,
            )


class ModelDiscoveryWorker(QThread):
    """Non-blocking background worker to query Gemini client.models.list()."""

    finished_ok = Signal(list, bool)  # (models: list[str], from_api: bool)
    failed = Signal(str)

    def __init__(self, api_key: str, timeout_seconds: float = 5.0) -> None:
        super().__init__()
        self._api_key = api_key
        self._timeout_seconds = timeout_seconds

    def run(self) -> None:
        try:
            models, from_api = fetch_available_gemini_models(
                api_key=self._api_key,
                timeout_seconds=self._timeout_seconds,
            )
            self.finished_ok.emit(models, from_api)
        except Exception as exc:
            self.failed.emit(str(exc))


class ModelConnectionTestWorker(QThread):
    """Run a real 1-token end-to-end ping on AI Model (and AI Judge Model if enabled)."""

    finished_test = Signal(bool, str)  # (all_ok, summary_text)

    def __init__(
        self,
        api_key: str,
        primary_model: str,
        judge_model: Optional[str] = None,
        ping_fn: Optional[PingCallable] = None,
    ) -> None:
        super().__init__()
        self._api_key = api_key
        self._primary_model = primary_model
        self._judge_model = judge_model
        self._ping_fn = ping_fn

    def _ping(self, model: str) -> tuple[bool, int, str]:
        if self._ping_fn is not None:
            return self._ping_fn(self._api_key, model)
        return ping_gemini_model(api_key=self._api_key, model=model, timeout_seconds=12.0)

    def run(self) -> None:
        parts: list[str] = []
        all_ok = True

        ok_p, ms_p, err_p = self._ping(self._primary_model)
        if ok_p:
            parts.append(f"✓ AI Model OK ({ms_p}ms)")
        else:
            all_ok = False
            parts.append(f"✗ AI Model ({self._primary_model}): {err_p}")

        if self._judge_model:
            ok_j, ms_j, err_j = self._ping(self._judge_model)
            if ok_j:
                parts.append(f"✓ Judge OK ({ms_j}ms)")
            else:
                all_ok = False
                parts.append(f"✗ Judge ({self._judge_model}): {err_j}")

        self.finished_test.emit(all_ok, "  |  ".join(parts))


@dataclass
class AIJudgeTask:
    item: ParsedItem
    equipped_slot: Optional[EquippedSlotItem]
    profile: BuildProfile
    result: EvalResult
    target_slot: Optional[str]
    api_key: str
    primary_model: str
    judge_model: str
    log_path: Path = ANOMALIES_LOG_PATH


class AIJudgeQueueWorker(QThread):
    """Persistent FIFO sequential worker for LLM-as-a-Judge — processes 1 item at a time in order."""

    anomaly_logged = Signal(int)
    judge_done = Signal(str, bool)  # (item_hash, agrees_with_tool)

    def __init__(self, judge_fn: Optional[JudgeCallable] = None) -> None:
        super().__init__()
        self._queue: deque[AIJudgeTask] = deque()
        self._cond = threading.Condition()
        self._stopping = False
        self._busy = False
        self._paused = False
        self._judge_fn = judge_fn

    @property
    def is_paused(self) -> bool:
        with self._cond:
            return self._paused

    def resume(self) -> None:
        """Resume the Judge queue after the user switches to a different model in Settings."""
        with self._cond:
            self._paused = False

    def enqueue(self, task: AIJudgeTask) -> int:
        """Append a task to the FIFO queue and wake the worker. Returns pending count."""
        with self._cond:
            if self._stopping or self._paused:
                return 0
            self._queue.append(task)
            pending = len(self._queue)
            if self._busy or pending > 1:
                logger.info(
                    "AI Judge queued '%s' (pending: %d)",
                    task.item.display_title,
                    pending,
                )
            self._cond.notify()
            return pending

    def stop(self) -> None:
        """Clear pending tasks and signal the worker loop to exit cleanly."""
        with self._cond:
            self._stopping = True
            self._queue.clear()
            self._cond.notify_all()

    def _process_task(self, task: AIJudgeTask) -> None:
        t0 = time.monotonic()
        try:
            eval_source = "ai" if task.result.source.startswith("ai:") else "local"
            payload_json = build_judge_payload(
                item=task.item,
                equipped_slot=task.equipped_slot,
                profile=task.profile,
                tool_verdict=task.result.verdict.value,
                tool_badge=task.result.comparison_badge,
                tool_reason=task.result.summary,
                eval_source=eval_source,
                target_slot=task.target_slot,
            )
            if self._judge_fn is not None:
                verdict_obj, tokens = self._judge_fn(
                    task.api_key, task.judge_model, JUDGE_SYSTEM_PROMPT, payload_json
                )
            else:
                verdict_obj, tokens = run_gemini_judge(
                    api_key=task.api_key,
                    model=task.judge_model,
                    system_prompt=JUDGE_SYSTEM_PROMPT,
                    user_payload_json=payload_json,
                    timeout_seconds=60.0,
                )

            elapsed_ms = int((time.monotonic() - t0) * 1000)
            if verdict_obj.agrees_with_tool:
                logger.info(
                    "AI Judge done (%s) in %dms (%d tok) on '%s': AGREE — confirmed %s",
                    task.judge_model,
                    elapsed_ms,
                    tokens,
                    task.item.display_title,
                    task.result.verdict.value,
                )
            else:
                eq_text: Optional[str] = None
                if task.equipped_slot is not None:
                    eq_text = (task.equipped_slot.item.raw_text or "").strip() or (
                        f"{task.equipped_slot.item.display_title} ({task.equipped_slot.item.item_class})"
                    )
                record = AnomalyRecord(
                    rules_version=RULES_VERSION,
                    primary_model=task.primary_model,
                    judge_model=task.judge_model,
                    eval_source=eval_source,
                    raw_item_text=(task.item.raw_text or "").strip() or task.item.display_title,
                    equipped_item_text=eq_text,
                    profile_snapshot=build_profile_snapshot(task.profile),
                    tool_verdict=task.result.verdict.value,
                    tool_badge=task.result.comparison_badge,
                    tool_reason=task.result.summary,
                    expected_verdict=verdict_obj.expected_verdict,
                    severity=verdict_obj.severity,
                    disagreement_reason=verdict_obj.disagreement_reason,
                    suspected_root_cause=verdict_obj.suspected_root_cause,
                )
                total = append_anomaly(record, log_path=task.log_path)
                logger.warning(
                    "AI Judge done (%s) in %dms (%d tok) on '%s': DISAGREE [%s] -> logged anomaly #%d "
                    "(tool=%s vs expected=%s | cause=%s | %s)",
                    task.judge_model,
                    elapsed_ms,
                    tokens,
                    task.item.display_title,
                    verdict_obj.severity,
                    total,
                    task.result.verdict.value,
                    verdict_obj.expected_verdict,
                    verdict_obj.suspected_root_cause,
                    verdict_obj.disagreement_reason,
                )
                self.anomaly_logged.emit(total)
            self.judge_done.emit(task.item.item_hash, verdict_obj.agrees_with_tool)
        except Exception as exc:
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            err_txt = str(exc)
            if "429" in err_txt or "RESOURCE_EXHAUSTED" in err_txt.upper():
                with self._cond:
                    self._queue.clear()
                    self._paused = True
                logger.warning(
                    "AI Judge paused for this session: daily quota reached on %s — switch model in Settings to resume",
                    task.judge_model,
                )
                return
            logger.warning(
                "AI Judge error (%s, %dms) on '%s': %s: %s",
                task.judge_model,
                elapsed_ms,
                task.item.display_title,
                type(exc).__name__,
                exc,
            )

    def run(self) -> None:
        while True:
            with self._cond:
                while not self._queue and not self._stopping:
                    self._cond.wait(timeout=0.5)
                if self._stopping:
                    return
                task = self._queue.popleft()
                self._busy = True

            try:
                self._process_task(task)
            finally:
                with self._cond:
                    self._busy = False
