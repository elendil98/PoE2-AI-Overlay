"""Unit tests for Debug & AI Judge config, JSONL anomaly logger rotation, and AIJudgeWorker."""

from __future__ import annotations

import json

from poe2_overlay.ai.base import AIJudgeResponse
from poe2_overlay.config import AppConfig
from poe2_overlay.core.anomalies_log import (
    AnomalyRecord,
    append_anomaly,
    count_anomalies,
    load_anomalies,
)
from poe2_overlay.core.item_parser import parse_poe2_item
from poe2_overlay.core.models import (
    BuildProfile,
    CharacterSummary,
    EquippedSlotItem,
    EvalResult,
    Verdict,
)
from poe2_overlay.core.stat_extractor import extract_item_stats
from poe2_overlay.ui.workers import AIJudgeWorker


def test_app_config_ai_judge_defaults_and_persistence(tmp_path):
    cfg_path = tmp_path / "config.json"
    cfg = AppConfig()
    assert cfg.ai_judge_enabled is False
    assert cfg.ai_judge_model == "gemini-3.5-flash"

    cfg.ai_judge_enabled = True
    cfg.ai_judge_model = "gemini-3.5-pro"
    cfg.save(cfg_path)

    reloaded = AppConfig.load(cfg_path)
    assert reloaded.ai_judge_enabled is True
    assert reloaded.ai_judge_model == "gemini-3.5-pro"


def test_anomalies_jsonl_append_and_rotation(tmp_path):
    log_path = tmp_path / "eval_anomalies.jsonl"
    for i in range(15):
        rec = AnomalyRecord(
            rules_version="v5",
            primary_model="gemini-3.5-flash-lite",
            judge_model="gemini-2.5-pro",
            eval_source="local" if i % 2 == 0 else "ai",
            raw_item_text=f"Item {i}",
            equipped_item_text="Equipped Item",
            profile_snapshot={"level": 55},
            tool_verdict="EQUIP",
            tool_badge="UPGRADE (+20%)",
            tool_reason="Reason",
            expected_verdict="SIDEGRADE",
            severity="major",
            disagreement_reason=f"Disagreement {i}",
            suspected_root_cause="uncapped_res_loss",
        )
        append_anomaly(rec, log_path=log_path, max_lines=10)

    assert count_anomalies(log_path) == 10
    loaded = load_anomalies(log_path)
    assert len(loaded) == 10
    # Kept the 10 most recent entries (5..14)
    assert loaded[0]["raw_item_text"] == "Item 5"
    assert loaded[-1]["raw_item_text"] == "Item 14"


def test_ai_judge_worker_logs_disagreement_and_swallows_errors(tmp_path, caplog):
    import logging
    from poe2_overlay.core.anomalies_log import ensure_anomalies_log

    log_path = tmp_path / "anomalies.jsonl"
    ensure_anomalies_log(log_path)
    assert log_path.exists()
    assert count_anomalies(log_path) == 0

    cand = parse_poe2_item(
        """Item Class: Helmets
Rarity: Rare
Test Helm
Spired Greathelm
--------
Armour: 149
--------
Item Level: 53
--------
+114 to maximum Life
"""
    )
    eq = parse_poe2_item(
        """Item Class: Helmets
Rarity: Rare
Old Helm
Solid Mask
--------
Evasion Rating: 140
--------
Item Level: 51
--------
+22% to Fire Resistance
+28% to Lightning Resistance
"""
    )
    assert cand is not None and eq is not None

    profile = BuildProfile(
        character=CharacterSummary(name="TestHero", char_class="Duelist", level=55),
        res_totals={"fire": 26, "cold": 27, "lightning": 44, "chaos": 12},
        res_gaps={"fire": -49, "cold": -48, "lightning": -31, "chaos": -63},
    )
    eq_slot = EquippedSlotItem(slot="Helmet", item=eq, stats=extract_item_stats(eq))
    tool_res = EvalResult(
        verdict=Verdict.EQUIP,
        comparison_badge="UPGRADE (+15%)",
        summary="Higher life.",
        source="local",
    )

    # 1. Disagreement -> writes structured JSONL record
    captured_payload: list[str] = []

    def _disagree_judge(api_key: str, model: str, sys_prompt: str, payload_json: str):
        captured_payload.append(payload_json)
        return (
            AIJudgeResponse(
                agrees_with_tool=False,
                expected_verdict="SIDEGRADE",
                severity="major",
                disagreement_reason="Drops 50% uncapped elemental resistances.",
                suspected_root_cause="uncapped_res_loss",
            ),
            420,
        )

    worker = AIJudgeWorker(
        item=cand,
        equipped_slot=eq_slot,
        profile=profile,
        result=tool_res,
        target_slot="Helmet",
        api_key="test-key",
        primary_model="gemini-3.5-flash-lite",
        judge_model="gemini-2.5-pro",
        log_path=log_path,
        judge_fn=_disagree_judge,
    )
    with caplog.at_level(logging.INFO, logger="poe2_overlay.workers"):
        worker.run()  # Run synchronously in unit test (no Qt event loop needed)
    assert any("DISAGREE" in rec.message for rec in caplog.records)

    assert len(captured_payload) == 1
    sent = json.loads(captured_payload[0])
    assert sent["target_slot"] == "Helmet"
    assert sent["tool_evaluation"]["verdict"] == "EQUIP"

    rows = load_anomalies(log_path)
    assert len(rows) == 1
    assert rows[0]["expected_verdict"] == "SIDEGRADE"
    assert rows[0]["suspected_root_cause"] == "uncapped_res_loss"
    assert rows[0]["eval_source"] == "local"

    # 2. Agreement -> logs INFO AGREE and does NOT append a second record
    def _agree_judge(api_key: str, model: str, sys_prompt: str, payload_json: str):
        return (
            AIJudgeResponse(
                agrees_with_tool=True,
                expected_verdict="EQUIP",
                severity="none",
                disagreement_reason="",
                suspected_root_cause="none",
            ),
            300,
        )

    worker_ok = AIJudgeWorker(
        item=cand,
        equipped_slot=eq_slot,
        profile=profile,
        result=tool_res,
        target_slot="Helmet",
        api_key="test-key",
        primary_model="gemini-3.5-flash-lite",
        judge_model="gemini-2.5-pro",
        log_path=log_path,
        judge_fn=_agree_judge,
    )
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="poe2_overlay.workers"):
        worker_ok.run()
    assert any("AGREE" in rec.message for rec in caplog.records)
    assert count_anomalies(log_path) == 1

    # 3. HTTP / rate-limit failure -> logs WARNING cleanly without raising
    def _failing_judge(api_key: str, model: str, sys_prompt: str, payload_json: str):
        raise RuntimeError("429 RESOURCE_EXHAUSTED")

    worker_err = AIJudgeWorker(
        item=cand,
        equipped_slot=eq_slot,
        profile=profile,
        result=tool_res,
        target_slot="Helmet",
        api_key="test-key",
        primary_model="gemini-3.5-flash-lite",
        judge_model="gemini-2.5-pro",
        log_path=log_path,
        judge_fn=_failing_judge,
    )
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="poe2_overlay.workers"):
        worker_err.run()
    assert any("AI Judge error" in rec.message and "429" in rec.message for rec in caplog.records)
    assert count_anomalies(log_path) == 1


def test_fetch_available_gemini_models_filtering_ranking_and_offline_cache(tmp_path):
    """Mock client.models.list() to verify filtering, smart ranking, and offline disk cache fallback."""
    from types import SimpleNamespace

    from poe2_overlay.ai.gemini_provider import (
        fetch_available_gemini_models,
        load_cached_gemini_models,
        pick_best_replacement,
        rank_models_for_judge,
        rank_models_for_primary,
    )

    fake_models = [
        SimpleNamespace(name="models/text-embedding-004", supported_actions=["embedContent"]),
        SimpleNamespace(name="models/gemini-embedding-001", supported_actions=["embedContent"]),
        SimpleNamespace(name="models/imagen-3.0-generate-002", supported_actions=["predict"]),
        SimpleNamespace(name="models/veo-2.0-generate-001", supported_actions=["predictLongRunning"]),
        SimpleNamespace(name="models/gemini-2.5-flash-tts", supported_actions=["generateContent"]),
        SimpleNamespace(name="models/gemini-robotics-er-1.5", supported_actions=["generateContent"]),
        SimpleNamespace(name="models/gemini-3-pro-image", supported_actions=["generateContent"]),
        SimpleNamespace(name="models/gemini-3.1-flash-image", supported_actions=["generateContent"]),
        SimpleNamespace(name="models/gemini-2.5-flash-image", supported_actions=["generateContent"]),
        SimpleNamespace(name="models/gemini-omni-flash-preview", supported_actions=["generateContent"]),
        SimpleNamespace(name="models/gemini-2.5-pro", supported_actions=["generateContent"]),
        SimpleNamespace(name="models/gemini-2.5-flash", supported_actions=["generateContent"]),
        SimpleNamespace(name="models/gemini-2.5-flash-lite", supported_actions=["generateContent"]),
        SimpleNamespace(name="models/gemini-2.0-flash", supported_actions=["generateContent"]),
        SimpleNamespace(name="models/gemini-3.8-flash", supported_actions=["generateContent"]),
        SimpleNamespace(name="models/gemini-3.5-flash-lite", supported_actions=["generateContent"]),
        SimpleNamespace(name="models/gemini-3.5-pro", supported_actions=["generateContent"]),
        SimpleNamespace(name="models/gemini-3.8-pro-preview", supported_actions=["generateContent"]),
    ]

    class _FakeClient:
        class models:
            @staticmethod
            def list():
                return fake_models

    cache_path = tmp_path / "models_cache.json"
    models, from_api = fetch_available_gemini_models(
        api_key="fake-key",
        cache_path=cache_path,
        client=_FakeClient(),
    )

    assert from_api is True
    assert cache_path.exists()
    # Non-generateContent and non-text Gemini models must be excluded
    assert "text-embedding-004" not in models
    assert "gemini-embedding-001" not in models
    assert "imagen-3.0-generate-002" not in models
    assert "veo-2.0-generate-001" not in models
    assert "gemini-2.5-flash-tts" not in models
    assert "gemini-robotics-er-1.5" not in models
    assert "gemini-3-pro-image" not in models
    assert "gemini-3.1-flash-image" not in models
    assert "gemini-2.5-flash-image" not in models
    assert "gemini-omni-flash-preview" not in models
    assert "gemini-2.5-pro" not in models
    assert "gemini-2.5-flash" not in models
    assert "gemini-2.5-flash-lite" not in models
    assert "gemini-3.8-flash" in models
    assert "gemini-3.5-pro" in models

    # Primary ranking puts newest flash-lite / flash on top
    primary = rank_models_for_primary(models)
    assert primary[0] == "gemini-3.5-flash-lite"
    assert primary[1] == "gemini-3.8-flash"

    # Judge ranking puts newest pro models on top (non-lite)
    judge = rank_models_for_judge(models)
    assert judge[0] == "gemini-3.8-pro-preview"
    assert judge[1] == "gemini-3.5-pro"

    # Deprecated model replacement picks best available for each role
    assert pick_best_replacement("gemini-2.5-pro", models, for_judge=True) == "gemini-3.8-pro-preview"
    assert pick_best_replacement("gemini-1.5-flash", models, for_judge=False) == "gemini-3.5-flash-lite"
    assert pick_best_replacement("gemini-3.8-flash", models, for_judge=False) == "gemini-3.8-flash"

    # Offline / API failure falls back to persisted disk cache
    class _BrokenClient:
        class models:
            @staticmethod
            def list():
                raise RuntimeError("network unreachable")

    cached_models, from_api_offline = fetch_available_gemini_models(
        api_key="fake-key",
        cache_path=cache_path,
        client=_BrokenClient(),
    )
    assert from_api_offline is False
    assert cached_models == load_cached_gemini_models(cache_path)
    assert "gemini-3.8-flash" in cached_models


def test_settings_dropdowns_update_and_warn_on_deprecated_model(monkeypatch):
    """Verify AdvisorMainWindow.apply_discovered_models updates both editable combos and auto-replaces deprecated IDs."""
    from PySide6.QtWidgets import QApplication

    from poe2_overlay.ui.main_window import AdvisorMainWindow

    app = QApplication.instance() or QApplication([])
    assert app is not None

    # Avoid real startup network call
    monkeypatch.setattr("poe2_overlay.ui.main_window.get_gemini_api_key", lambda: "")

    cfg = AppConfig()
    cfg.ai.model = "gemini-3.5-flash-lite"
    cfg.ai_judge_model = "gemini-2.5-pro"  # Deprecated model!

    win = AdvisorMainWindow(cfg)
    try:
        assert win._model_combo.isEditable() is True
        assert win._ai_judge_model_combo.isEditable() is True

        available = ["gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-3.5-pro"]
        switches = win.apply_discovered_models(available, from_api=True)

        # Primary model is still valid -> preserved
        assert win._model_combo.currentText() == "gemini-3.5-flash-lite"
        # Deprecated judge model 'gemini-2.5-pro' -> auto-switched to 'gemini-3.5-pro' with warning
        assert win._ai_judge_model_combo.currentText() == "gemini-3.5-pro"
        assert len(switches) == 1
        assert "gemini-2.5-pro" in switches[0]
        assert "gemini-3.5-pro" in switches[0]
    finally:
        win.close()


def test_ping_gemini_model_and_connection_test_worker():
    """Verify 1-token ping helper and ModelConnectionTestWorker for OK and 404 cases."""
    from poe2_overlay.ai.gemini_provider import ping_gemini_model
    from poe2_overlay.ui.workers import ModelConnectionTestWorker

    class _OkClient:
        class models:
            @staticmethod
            def generate_content(**kwargs):
                return type("R", (), {"text": "OK"})()

    class _NotFoundClient:
        class models:
            @staticmethod
            def generate_content(**kwargs):
                raise RuntimeError("404 NOT_FOUND: model not available for new users")

    ok, ms, msg = ping_gemini_model("k", "gemini-3.8-flash", client=_OkClient())
    assert ok is True and ms >= 0 and msg == "OK"

    ok2, _ms2, msg2 = ping_gemini_model("k", "gemini-2.5-pro", client=_NotFoundClient())
    assert ok2 is False and "404" in msg2

    # Worker: both primary & judge OK
    results: list[tuple[bool, str]] = []
    w_ok = ModelConnectionTestWorker(
        api_key="k",
        primary_model="gemini-3.5-flash-lite",
        judge_model="gemini-3.8-flash",
        ping_fn=lambda _k, m: (True, 180 if "lite" in m else 310, "OK"),
    )
    w_ok.finished_test.connect(lambda flag, txt: results.append((flag, txt)))
    w_ok.run()
    assert len(results) == 1
    assert results[0][0] is True
    assert "AI Model OK (180ms)" in results[0][1]
    assert "Judge OK (310ms)" in results[0][1]

    # Worker: judge returns 404
    results.clear()
    w_fail = ModelConnectionTestWorker(
        api_key="k",
        primary_model="gemini-3.5-flash-lite",
        judge_model="gemini-2.5-pro",
        ping_fn=lambda _k, m: (True, 150, "OK") if "lite" in m else (False, 90, "404 NOT_FOUND — switch model"),
    )
    w_fail.finished_test.connect(lambda flag, txt: results.append((flag, txt)))
    w_fail.run()
    assert len(results) == 1
    assert results[0][0] is False
    assert "404 NOT_FOUND" in results[0][1]


def test_ping_gemini_model_thinking_config_and_400_fallback():
    """Verify ping_gemini_model sets MINIMAL thinking for Gemini 3.x and falls back cleanly on 400."""
    from poe2_overlay.ai.gemini_provider import ping_gemini_model

    calls: list[dict] = []

    class _FallbackClient:
        class models:
            @staticmethod
            def generate_content(**kwargs):
                calls.append(kwargs)
                cfg = kwargs.get("config")
                if getattr(cfg, "thinking_config", None) is not None:
                    raise RuntimeError("400 INVALID_ARGUMENT: thinking_config not supported")
                return type("R", (), {"text": "OK"})()

    ok, _ms, msg = ping_gemini_model("k", "gemini-3.8-flash", client=_FallbackClient())
    assert ok is True and msg == "OK"
    assert len(calls) == 2
    assert calls[0]["config"].thinking_config is not None
    assert calls[0]["config"].max_output_tokens == 16
    assert calls[1]["config"].thinking_config is None


def test_ai_judge_queue_worker_strict_fifo_order_and_clean_stop(tmp_path):
    """Verify AIJudgeQueueWorker processes rapidly enqueued items strictly in FIFO order and stops cleanly."""
    import threading

    from poe2_overlay.ui.workers import AIJudgeQueueWorker, AIJudgeTask

    log_path = tmp_path / "fifo_anomalies.jsonl"
    profile = BuildProfile(
        character=CharacterSummary(name="TestHero", char_class="Duelist", level=55),
    )

    processed_order: list[str] = []
    all_three_done = threading.Event()

    def _fifo_judge(api_key: str, model: str, sys_prompt: str, payload_json: str):
        data = json.loads(payload_json)
        cand_txt = data["candidate_item_text"]
        for tag in ("Item Alpha", "Item Beta", "Item Gamma"):
            if tag in cand_txt:
                processed_order.append(tag)
                break
        if len(processed_order) >= 3:
            all_three_done.set()
        return (
            AIJudgeResponse(
                agrees_with_tool=True,
                expected_verdict="SIDEGRADE",
                severity="none",
                disagreement_reason="",
                suspected_root_cause="none",
            ),
            200,
        )

    worker = AIJudgeQueueWorker(judge_fn=_fifo_judge)
    worker.start()
    try:
        for name in ("Item Alpha", "Item Beta", "Item Gamma"):
            it = parse_poe2_item(
                f"Item Class: Rings\nRarity: Rare\n{name}\nRuby Ring\n--------\nItem Level: 50\n--------\n+40 to maximum Life\n"
            )
            assert it is not None
            worker.enqueue(
                AIJudgeTask(
                    item=it,
                    equipped_slot=None,
                    profile=profile,
                    result=EvalResult(verdict=Verdict.SIDEGRADE, summary="ok", source="local"),
                    target_slot="Ring 1",
                    api_key="k",
                    primary_model="gemini-3.5-flash-lite",
                    judge_model="gemini-3.8-flash",
                    log_path=log_path,
                )
            )

        assert all_three_done.wait(timeout=5.0), "FIFO queue worker did not process all 3 items in time"
        assert processed_order == ["Item Alpha", "Item Beta", "Item Gamma"]
    finally:
        worker.stop()
        assert worker.wait(2000) is True


def test_run_gemini_judge_thinking_config_and_chance_base_prompt():
    """Verify run_gemini_judge bounds thinking (MINIMAL on 3.x, budget=1024 on 2.5) and prompt covers Chance bases."""
    from google.genai import types

    from poe2_overlay.ai.gemini_provider import run_gemini_judge
    from poe2_overlay.ai.prompts import JUDGE_SYSTEM_PROMPT

    assert "Orb of Chance" in JUDGE_SYSTEM_PROMPT
    assert "Headhunter" in JUDGE_SYSTEM_PROMPT

    recorded_cfgs: list[types.GenerateContentConfig] = []

    class _FakeJudgeClient:
        class models:
            @staticmethod
            def generate_content(**kwargs):
                recorded_cfgs.append(kwargs["config"])
                payload = json.dumps({
                    "agrees_with_tool": True,
                    "expected_verdict": "KEEP FOR TRADE",
                    "severity": "none",
                    "disagreement_reason": "",
                    "suspected_root_cause": "none",
                })
                return type("R", (), {"text": payload, "usage_metadata": None})()

    run_gemini_judge("k", "gemini-3.5-flash", JUDGE_SYSTEM_PROMPT, "{}", client=_FakeJudgeClient())
    run_gemini_judge("k", "gemini-2.5-flash", JUDGE_SYSTEM_PROMPT, "{}", client=_FakeJudgeClient())

    assert len(recorded_cfgs) == 2
    assert recorded_cfgs[0].thinking_config is not None
    assert recorded_cfgs[0].thinking_config.thinking_level == types.ThinkingLevel.MINIMAL
    assert recorded_cfgs[1].thinking_config is not None
    assert recorded_cfgs[1].thinking_config.thinking_budget == 1024


def test_ai_judge_queue_auto_pauses_on_429_and_resumes(tmp_path, caplog):
    """On 429 RESOURCE_EXHAUSTED, AIJudgeQueueWorker clears pending tasks, pauses, logs once, and supports resume."""
    import logging
    import threading

    from poe2_overlay.ui.workers import AIJudgeQueueWorker, AIJudgeTask

    calls = 0
    hit_429 = threading.Event()

    def _quota_exceeded_judge(api_key: str, model: str, sys_prompt: str, payload_json: str):
        nonlocal calls
        calls += 1
        hit_429.set()
        raise RuntimeError("429 RESOURCE_EXHAUSTED: daily quota exceeded")

    profile = BuildProfile(character=CharacterSummary(name="TestHero", char_class="Duelist", level=55))
    worker = AIJudgeQueueWorker(judge_fn=_quota_exceeded_judge)
    worker.start()
    try:
        with caplog.at_level(logging.WARNING, logger="poe2_overlay.workers"):
            for idx in range(3):
                it = parse_poe2_item(
                    f"Item Class: Rings\nRarity: Rare\nRing {idx}\nRuby Ring\n--------\nItem Level: 50\n--------\n+40 to maximum Life\n"
                )
                assert it is not None
                worker.enqueue(
                    AIJudgeTask(
                        item=it,
                        equipped_slot=None,
                        profile=profile,
                        result=EvalResult(verdict=Verdict.SIDEGRADE, summary="ok", source="local"),
                        target_slot="Ring 1",
                        api_key="k",
                        primary_model="gemini-3.5-flash-lite",
                        judge_model="gemini-3.5-flash",
                        log_path=tmp_path / "anomalies.jsonl",
                    )
                )
            assert hit_429.wait(timeout=3.0)
            # Wait briefly for exception handler to set paused & clear queue
            for _ in range(40):
                if worker.is_paused:
                    break
                threading.Event().wait(0.02)

        assert worker.is_paused is True
        assert calls == 1
        assert any("AI Judge paused for this session" in rec.message for rec in caplog.records)

        # Further enqueues while paused are ignored (return 0)
        it_extra = parse_poe2_item(
            "Item Class: Rings\nRarity: Rare\nExtra Ring\nRuby Ring\n--------\nItem Level: 50\n--------\n+40 to maximum Life\n"
        )
        assert it_extra is not None
        assert (
            worker.enqueue(
                AIJudgeTask(
                    item=it_extra,
                    equipped_slot=None,
                    profile=profile,
                    result=EvalResult(verdict=Verdict.SIDEGRADE, summary="ok", source="local"),
                    target_slot="Ring 1",
                    api_key="k",
                    primary_model="gemini-3.5-flash-lite",
                    judge_model="gemini-3.5-flash",
                    log_path=tmp_path / "anomalies.jsonl",
                )
            )
            == 0
        )

        # Switching model in Settings calls resume()
        worker.resume()
        assert worker.is_paused is False
    finally:
        worker.stop()
        assert worker.wait(2000) is True


def test_scan_history_flight_recorder_deduplication(tmp_path):
    """Verify scan_history.jsonl deduplicates by deterministic scan_id and tracks unjudged count."""
    from poe2_overlay.core.anomalies_log import (
        ScanSnapshotRecord,
        compute_scan_id,
        count_unjudged_scans,
        load_scan_history,
        record_scan_snapshot,
    )

    hist_path = tmp_path / "scan_history.jsonl"
    sid1 = compute_scan_id("Raw Item A", "Equipped X", "v7")
    sid1_dup = compute_scan_id("Raw Item A", "Equipped X", "v7")
    sid2_new_ver = compute_scan_id("Raw Item A", "Equipped X", "v8")
    assert sid1 == sid1_dup
    assert sid1 != sid2_new_ver

    rec1 = ScanSnapshotRecord(
        scan_id=sid1,
        rules_version="v7",
        primary_model="gemini-3.5-flash-lite",
        eval_source="local",
        target_slot="Helmet",
        raw_item_text="Raw Item A",
        equipped_item_text="Equipped X",
        profile_snapshot={"level": 55},
        tool_verdict="DISENCHANT",
        tool_badge="DOWNGRADE (-30%)",
        tool_reason="Weaker.",
    )
    assert record_scan_snapshot(rec1, log_path=hist_path) is True
    # Exact duplicate scan_id must be ignored
    assert record_scan_snapshot(rec1, log_path=hist_path) is False
    assert count_unjudged_scans(hist_path) == 1

    # Different rules_version creates a distinct scan_id and is appended
    rec2 = rec1.model_copy(update={"scan_id": sid2_new_ver, "rules_version": "v8"})
    assert record_scan_snapshot(rec2, log_path=hist_path) is True
    assert len(load_scan_history(hist_path)) == 2
    assert count_unjudged_scans(hist_path) == 2


def test_batch_judge_multi_model_rotation_on_429_and_resumability(tmp_path):
    """Verify batch_judge.py rotates cleanly on 429/503, logs anomalies, and resumes unjudged scans."""
    import importlib.util
    import sys
    from pathlib import Path

    from poe2_overlay.core.anomalies_log import (
        ScanSnapshotRecord,
        compute_scan_id,
        load_scan_history,
        record_scan_snapshot,
    )

    spec = importlib.util.spec_from_file_location("batch_judge", Path("scripts/batch_judge.py"))
    assert spec is not None and spec.loader is not None
    batch_mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = batch_mod
    spec.loader.exec_module(batch_mod)

    hist_path = tmp_path / "scan_history.jsonl"
    anom_path = tmp_path / "eval_anomalies.jsonl"

    # Seed 5 unjudged scans
    for i in range(5):
        raw = f"Rare Helmet {i}"
        record_scan_snapshot(
            ScanSnapshotRecord(
                scan_id=compute_scan_id(raw, "Old Helmet", "v7"),
                rules_version="v7",
                primary_model="gemini-3.5-flash-lite",
                eval_source="local",
                target_slot="Helmet",
                raw_item_text=raw,
                equipped_item_text="Old Helmet",
                profile_snapshot={"level": 55},
                tool_verdict="DISENCHANT",
                tool_badge="DOWNGRADE",
                tool_reason="Weaker.",
            ),
            log_path=hist_path,
        )

    calls_per_model: dict[str, int] = {}

    def _mock_judge(api_key: str, model: str, sys_prompt: str, payload_json: str):
        calls_per_model[model] = calls_per_model.get(model, 0) + 1
        if model == "model-A":
            if calls_per_model[model] == 2:
                raise RuntimeError("429 RESOURCE_EXHAUSTED")
            return (
                AIJudgeResponse(
                    agrees_with_tool=True,
                    expected_verdict="DISENCHANT",
                    severity="none",
                    disagreement_reason="",
                    suspected_root_cause="none",
                ),
                150,
            )
        if model == "model-B":
            raise RuntimeError("503 UNAVAILABLE")
        # model-C processes up to per_model_limit=2 and flags scan #1 as DISAGREE
        data = json.loads(payload_json)
        if "Helmet 1" in data["candidate_item_text"]:
            return (
                AIJudgeResponse(
                    agrees_with_tool=False,
                    expected_verdict="SIDEGRADE",
                    severity="major",
                    disagreement_reason="Strong armour and life base.",
                    suspected_root_cause="strong_base_discarded",
                ),
                200,
            )
        return (
            AIJudgeResponse(
                agrees_with_tool=True,
                expected_verdict="DISENCHANT",
                severity="none",
                disagreement_reason="",
                suspected_root_cause="none",
            ),
            160,
        )

    # First batch run: model-A does 1 then 429; model-B hits 503; model-C does 2 (limit=2) -> 3 done, 2 left!
    summary1 = batch_mod.run_batch_judge(
        api_key="k",
        models=["model-A", "model-B", "model-C"],
        per_model_limit=2,
        scan_history_path=hist_path,
        anomalies_path=anom_path,
        judge_fn=_mock_judge,
        verbose=False,
    )
    assert summary1.processed_by_model["model-A"] == 1
    assert summary1.processed_by_model["model-B"] == 0
    assert summary1.processed_by_model["model-C"] == 2
    assert "model-A" in summary1.rate_limited_models
    assert "model-B" in summary1.unavailable_models
    assert summary1.anomalies_logged == 1
    assert summary1.remaining_unjudged == 2
    assert count_anomalies(anom_path) == 1

    # Second run ("next day"): resumes and finishes the remaining 2 scans without re-judging the first 3
    summary2 = batch_mod.run_batch_judge(
        api_key="k",
        models=["model-C"],
        per_model_limit=10,
        scan_history_path=hist_path,
        anomalies_path=anom_path,
        judge_fn=_mock_judge,
        verbose=False,
    )
    assert summary2.processed_by_model["model-C"] == 2
    assert summary2.remaining_unjudged == 0
    all_rows = load_scan_history(hist_path)
    assert all(r.get("judged_by") is not None for r in all_rows)


