# PoE2 AI-Overlay

A lightweight, controller-friendly, AI-powered desktop overlay for **Path of Exile 2** on Windows (*Windowed Fullscreen*).

Built with Python (`PySide6` + Win32 APIs). Does not use Overwolf, Electron, low-level keyboard hooks, or memory reading, and uses `WS_EX_NOACTIVATE` + `MA_NOACTIVATE` so overlays do not steal focus from Steam Input controllers.

---

## Key Features

- **No-Focus Overlay:** Uses `WS_EX_NOACTIVATE` + `MA_NOACTIVATE` so popups and the side HUD do not disrupt Steam Input controller focus in Path of Exile 2.
- **Single-Key Hotkeys (No `Alt` Conflicts):**
  - `F5` — Inspect hovered item (automatically triggers PoE 2's native clipboard copy)
  - `F6` — Mark inspected item as Equipped — **or request AI Craft Advice** when hovering an already-equipped item!
  - `F7` — Show / Hide main Overlay window
  - `F8` — Open Build Sync (`My Gear`) tab
  - `F9` — Toggle collapsible In-Game Side HUD
  *(All keys are 100% remappable in the **Hotkeys** tab.)*
- **3-Tier Low-Token Evaluation Engine:**
  - **Tier 0 (SQLite Cache — 0 tokens, <0.5 ms):** Instant hit on re-inspected items; auto-invalidates when your gear or build changes.
  - **Tier 1 (Local Rules — 0 tokens, <1 ms):** Complete PoE 2 class coverage (`Tower Shields`, `Crest Shields`, `Targes`, `Bucklers`, `Traps`, `Talismans`, `Quarterstaves`, etc.), martial weapon-class locking, normalized stat scoring, Equipped-Unique protection, deterministic **Flask & Charm** comparator, **Rune Socket Potential** (`✦`), **Orb of Chance white-base** detector (`Heavy Belt → Headhunter`, `Stellar Amulet → Astramentis`, etc.), and level-aware disposal routing (`SALVAGE` > `DISENCHANT` > `SELL` / `CRAFT`).
  - **Tier 2 (Compact AI Smart — ~160–220 tokens):** Escalates only genuine trade-offs, Uniques, and off-meta market items (`KEEP FOR TRADE`) to **Google Gemini** (`gemini-3.5-flash-lite` with automatic `503` fallback to `gemini-3.5-flash`), OpenAI, or local Ollama.
- **Equipped Gear Craft Advisor (`F5 → F6`):** Press `F6` on any equipped item for PoE 2-accurate crafting advice (`Augmentation`, `Regal`, `Exalted`, `Chaos Orb` risk check, `Artificer's Orb` + best Rune, and Quality).
- **Build & Guides Dashboard (5 Sub-Tabs) + Official PoB2 Passive Tree RAG:**
  - **Fast `poe.ninja` → `Paste PoB Code` Workflow:** Save your character's `poe.ninja` URL on the active profile (in **My Gear** or **Build & Guides → Overview**), click **Open Link** to open it in your browser, copy the PoB2 export code, and click **Paste PoB Code**. *(Direct HTTP auto-sync is intentionally not used due to Cloudflare restrictions.)*
  - **`Overview`:** KPI summary cards, quick Build Import card, and one-click `Sync Tree DB`.
  - **`Skills`:** Core Skills selector with automatic **Support Gem** filtering during PoB2 imports.
  - **`Guides & AI`:** Reference build URLs and Strict/Flexible AI Blueprint synthesis (enabling separate `vs Equip` and `vs Build` scoring).
  - **`Tree Roadmap`:** Class-aware Passive Tree Diff (resolves `isSwitchable=true` nodes per class, e.g. *Armed to the Teeth* for Duelist instead of base *Ricochet*) and realistic **AI Progression Roadmap** (`TO ADD` with pathing/anoint awareness, `TO REMOVE (Respec)`, and `OPTIONAL / LONG-TERM / TRANSITIONAL`) with automatic post-parse consistency guardrails (e.g. keeping *Iron Reflexes* out of respec).
  - **`Quests` (Acts 1–5):** Track all 16 permanent campaign rewards (9 fixed + 7 choice dropdowns showing real effects and updating totals live), with **Save Quests** visual confirmation (`✓ Saved`), **Home → Profile Readiness** (`[OK]`) integration, and non-double-counted AI context alongside PoB2 `<PlayerStat>` values.
- **In-Game Quality of Life:**
  - **50-Character Vendor & Stash Regex Generator:** 5 build-aware presets (*Smart*, *Resistances*, *Weapon*, *Boots*, *Defence*) with 1-click copy in **Home** and the **Side HUD**.
  - **Read-Only `Client.txt` Live Watcher:** Auto-tracks level-ups, current zone, area level, and deaths per zone without reading game memory.
  - **Affix Tier Highlighting:** Color-codes PoE 2 affix quality (`T1` gold/orange, `T2–T3` green, `T4–T5` blue, `T6+` gray; Unique modifiers with dark-orange `◆`).
  - **Multi-Character Profiles & Live `Logs` Tab:** Create, rename, switch, or delete isolated character profiles (`data/profiles/<name>/`) and monitor live scan & AI diagnostics in real time.

---

## Quick Start

### Option A — Standalone Windows Release (Recommended)
1. Download and extract **`PoE2-AI-Overlay-v1.0.0-win64.zip`** from the [Releases](../../releases) page.
2. Run **`PoE2-AI-Overlay.exe`**.
3. *(Optional, for Tier 2 AI & Craft Advice)* Open the **Settings** tab, paste your personal **Gemini API Key** (saved locally to `.env`), and click **Save Settings**.
4. Open **My Gear** (or **Build & Guides → Overview**), save your `poe.ninja` character link and click **Open Link** to copy your Path of Building 2 export code, then click **Paste PoB Code** (or equip items directly in-game with `F5` → `F6`).
5. In Path of Exile 2 (*Windowed Fullscreen*), hover any item and press **`F5`**. Press **`F9`** anytime to toggle the collapsible Side HUD.

### Option B — From Source (Python 3.10+)
1. Create a virtual environment and install dependencies (`pip install -e .[dev]`).
2. Double-click **`start_overlay.bat`** (launches silently with `pythonw.exe` and shows the custom icon in the Windows Taskbar and System Tray).

---

## Development & Tests

```powershell
# Run automated unit test suite (100 tests)
.\.venv\Scripts\pytest.exe -v

# Run 10,000-item PoE 2 offline fuzzer (powered by PathOfBuilding-PoE2 bases & mods, 0 tokens)
.\.venv\Scripts\python.exe scripts\fuzz_evaluator.py

# Build standalone Windows .exe + clean release zip + SHA-256 checksum
.\release\prepare_release.ps1 -Version "1.0.0"
```

---

## License

Released under the [MIT License](LICENSE).
