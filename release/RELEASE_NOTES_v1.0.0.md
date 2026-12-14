# PoE2 AI-Advisor v1.0.0

Lightweight, controller-friendly (**Steam Input safe**), hybrid AI desktop overlay for **Path of Exile 2** on Windows (*Windowed Fullscreen*).

---

## Key Features
* **Zero Steam Input / `Alt` Conflicts:** Uses native Win32 `RegisterHotKey` with single function keys (`F5`–`F9`, fully customizable) and event-driven `WM_CLIPBOARDUPDATE` — no low-level keyboard hooks, no memory reading, 100% compliant with GGG third-party guidelines.
* **True No-Focus Overlay (`PySide6`):** Frameless gothic overlay (`WS_EX_NOACTIVATE` + `MA_NOACTIVATE`) that never steals focus from Path of Exile 2 or interrupts controller input.
* **3-Tier Low-Token Item Evaluation Engine:**
  * **Tier 0 (SQLite Cache):** Instant `0-token` repeat lookups.
  * **Tier 1 (Local Rules, <1ms, 0 tokens):** Complete PoE 2 item class coverage (including `Tower Shields`, `Crest Shields`, `Targes`, `Bucklers`, `Traps`, `Talismans`, `Quarterstaves`), martial weapon-class locking, normalized stat scoring, Equipped-Unique protection, deterministic **Flask & Charm** comparator, **Rune Socket Potential** (`✦`), **Orb of Chance white-base** detector (`Heavy Belt → Headhunter`, `Stellar Amulet → Astramentis`, etc.), and PoE 2 disposal routing (`SALVAGE` > `DISENCHANT` > `SELL` / `CRAFT`).
  * **Tier 2 (Google Gemini AI, ~160–220 tokens):** On-demand nuanced analysis for ambiguous trade-offs, Unique mechanics, and off-meta market value (`KEEP FOR TRADE`).
* **Equipped Gear Craft Advisor (`F5 → F6`):** Press `F6` on any currently equipped item to get PoE 2-accurate crafting advice (`Augmentation`, `Regal`, `Exalted`, `Chaos Orb` risk check, `Artificer's Orb` + best Rune, Quality).
* **Build & Guides Advisor + Official PoB2 Passive Tree RAG:** Import builds via Path of Building 2 code, manage multiple character profiles, synthesize Strict/Flexible Build Blueprints, and get 100% verified PoE 2 passive notables directly from `PathOfBuilding-PoE2`.
* **In-Game Quality of Life:**
  * **50-Character Vendor & Stash Regex Generator** (5 build-aware presets in Home + 1-click button in Side HUD).
  * **Read-Only `Client.txt` Live Watcher:** Auto-tracks level-ups, current zone, area level, and deaths per zone.
  * **Live Diagnostic `Logs` Tab:** Real-time scan, AI latency, and error stream saved to `data/app.log`.

---

## Quick Start (Windows)
1. Download and extract `PoE2-AI-Advisor-v1.0.0-win64.zip`.
2. Run `PoE2-AI-Advisor.exe`.
3. *(Optional, for Tier 2 AI & Craft Advice)* Open **Settings**, paste your personal Google AI Studio `GEMINI_API_KEY`, and click **Save Settings**.
4. Open **My Gear** to import your Path of Building 2 code (or equip items directly in-game with `F5 → F6`).
5. Set Path of Exile 2 to **Windowed Fullscreen**, hover any item, and press **`F5`**!

## Default Hotkeys
* **`F5`** — Inspect hovered item
* **`F6`** — Equip last inspected item *(or **Craft Advice** if already equipped)*
* **`F7`** — Show / Hide Advisor window
* **`F8`** — Open Build Sync (`My Gear`)
* **`F9`** — Toggle In-Game Side HUD

---

## Checksum (SHA-256)
```text
be314894a6581f6840a655e7a2245aa946002af0877c07a8cceb41b6245dd015  PoE2-AI-Advisor-v1.0.0-win64.zip
```
