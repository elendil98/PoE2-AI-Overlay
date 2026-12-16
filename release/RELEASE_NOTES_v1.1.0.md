# PoE2 AI-Overlay v1.1.0

Major architecture refactor, calibrated build-agnostic evaluation engine (**RULES_VERSION v7**), dynamic Gemini model discovery, and the new **Flight Recorder + Offline Multi-Model Batch Judge** QA workflow.

---

## Highlights & New Features

- **Calibrated Build-Agnostic Evaluation Engine (`RULES_VERSION v7`):**
  - Dynamic weapon damage-type weights derived automatically from the active build's `stat_weights`, archetype, and skills (no hardcoded build bias).
  - Requirement-agnostic scoring: Level and Str/Dex/Int requirements never block a clear upgrade (freely respeccable in PoE 2).
  - Empty Rune socket projection (`RUNE POTENTIAL`) for both weapons and armour — including **Corrupted** items that already have empty sockets.
  - Caster weapons (`Wands`, `Sceptres`, `Staves`) scored on Spell/Minion/Elemental Skill Levels, Spell Damage, Cast Speed & Spirit instead of physical attack DPS.
  - Hard post-AI guardrails: never recommends `EQUIP` when dropping `>= 35%` uncapped elemental resistances, and never rates 0% Movement Speed Boots as `EQUIP`/`SIDEGRADE` at level `>= 35`.
  - Tighter Magic (`CRAFT / REGAL`) filtering: ignores dead T1–T3 mods (e.g. Thorns), enforces Movement Speed on Boots, and filters incompatible defense bases (e.g. pure ES on Armour/Life builds).
  - Automatic cache version invalidation & stale entry purging (`RULES_VERSION`) whenever scoring rules are updated.
- **Dynamic Gemini Model Discovery & Connection Test:**
  - Automatically queries `client.models.list()` in the background on startup (and via **`Refresh Models ↻`** in Settings), filtering out non-text/deprecated models and caching results offline.
  - Both **AI Model** and **AI Judge Model** dropdowns are editable and automatically warn + suggest the best replacement if a saved model is deprecated.
  - New **`Test Connection ⚡`** button in Settings runs a real 1-token ping with latency (ms) and exact error codes (`404`, `403`, `429`, `503`, `Timeout`).
- **Debug & AI Judge — Flight Recorder & Offline Batch Verification:**
  - New **Verification Mode** in Settings (`Off` / `Offline Recorder only (recommended)` / `Live AI Judge in-game`) with live pending scan & anomaly counters.
  - Records non-trivial scans to `logs/scan_history.jsonl` at **0 API cost during gameplay**.
  - New resumable multi-model CLI (`scripts/batch_judge.py`) rotates automatically across available Gemini models on `429`/`503` and logs disagreements to `logs/eval_anomalies.jsonl` (inspectable via `scripts/inspect_anomalies.py`).
- **Architecture & Reliability Hardening:**
  - Refactored core into clean Single Source of Truth modules (`item_taxonomy.py`, `disposal_rules.py`, `flask_charm_rules.py`, `io_utils.py`, `anomalies_log.py`, `ui/workers.py`).
  - SQLite WAL mode with deterministic connection closing (`contextlib.closing`), LRU eviction cap, atomic JSON config writes, and `.corrupt.bak` recovery.
  - Full type safety & lint cleanliness: **70/70 pytest tests passing**, **0 `ruff` errors**, **0 `mypy` errors** across 41 source files.

---

## Windows Quick Start

1. Download **`PoE2-AI-Overlay-v1.1.0-win64.zip`** below and extract it to a folder (e.g. `C:\Tools\PoE2-AI-Overlay\`).
2. Run **`PoE2-AI-Overlay.exe`**.
3. Open **Settings**, paste your personal **Gemini API Key**, click **`Refresh Models ↻`** and **`Test Connection ⚡`**, then click **Save Settings**.
4. Import your build in **My Gear** (PoB2 code, `pobb.in`, or `poe.ninja`) and press **`F5`** on any item in Path of Exile 2 (*Windowed Fullscreen*).

> **Upgrading from v1.0.0:** Keep your existing `.env` and `data/` folder next to the new `PoE2-AI-Overlay.exe` — all your character profiles (`data/profiles/`) are 100% preserved, and old pre-v7 cache entries are automatically purged on first launch.

---

## Verification

Verify the zip integrity against **`SHA256SUMS.txt`**:
```powershell
Get-FileHash .\PoE2-AI-Overlay-v1.1.0-win64.zip -Algorithm SHA256
```
