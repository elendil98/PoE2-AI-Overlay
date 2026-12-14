# PoE2 AI-Advisor

A lightweight, controller-friendly, AI-powered desktop overlay for **Path of Exile 2** on Windows (*Windowed Fullscreen*).

Built with pure Python (`PySide6` + native Win32 APIs) — zero Overwolf, zero Electron, zero virtual controller drivers, and **zero focus stealing** when playing with a controller via Steam Input.

---

## Key Features

- **Strictly No-Focus Overlay:** Uses native `WS_EX_NOACTIVATE` + `MA_NOACTIVATE` so popups and the collapsible side HUD never disconnect your Steam Input controller from Path of Exile 2.
- **Single-Key Hotkeys (Zero `Alt` Conflicts):**
  - `F5` — Inspect hovered item (automatically triggers PoE 2's native clipboard copy)
  - `F6` — Mark inspected item as Equipped (updates gear, resistances, and attribute margins locally at 0 tokens)
  - `F7` — Show / Hide main Advisor window
  - `F8` — Open Build Sync (`My Gear`) tab
  - `F9` — Toggle collapsible In-Game Side HUD
  *(All keys are 100% remappable in the **Hotkeys** tab.)*
- **3-Tier Low-Token Evaluation Engine:**
  - **Tier 0 (SQLite Cache — 0 tokens, <0.5 ms):** Instant hit on re-inspected items; auto-invalidates when your gear or build changes.
  - **Tier 1 (Local Rules — 0 tokens, <1 ms):** Instantly flags `CURRENTLY EQUIPPED` items, discards incompatible trash (`SELL / SALVAGE`), promotes safe mathematical upgrades (`EQUIP`), and compares across all 3 Charm slots & both Ring slots.
  - **Tier 2 (Compact AI Smart — ~220–250 tokens):** Escalates only genuine trade-offs, Uniques, and off-meta market items to **Google Gemini** (`gemini-3.5-flash-lite`, `thinking_level=MINIMAL`), OpenAI, or local Ollama.
- **Affix Tier Highlighting:** Parses PoE 2 advanced modifier headers and color-codes affix quality (`T1` gold/orange, `T2–T3` green, `T4–T5` blue, `T6+` gray; Unique modifiers with dark-orange `◆`).
- **Multi-Character Profiles:** Switch, create, or delete isolated character profiles (`data/profiles/<name>/`) without losing your equipped gear or build settings.
- **Build Sync:** Import Path of Building 2 export codes (from PoB2, `pobb.in`, or `poe.ninja`'s *Copy PoB code* button) and track live resistance caps, attribute margins, active skills, and passive point count.

---

## Quick Start

1. Double-click **`start_overlay.bat`** (launches silently with `pythonw.exe` and shows the custom icon in the Windows Taskbar and System Tray).
2. Open the **Settings** tab and paste your personal **Gemini API Key** (saved locally to `.env`).
3. Open **My Gear**, paste your Path of Building 2 export code, and click **Import & Sync** (or equip items directly in-game with `F5` → `F6`).
4. In Path of Exile 2 (*Windowed Fullscreen*), hover any item and press **`F5`**. Press **`F9`** anytime to toggle the collapsible Side HUD.

---

## Development & Tests

```powershell
# Run automated test suite
.\.venv\Scripts\pytest.exe -v

# Optional: build a standalone Windows .exe (requires PyInstaller)
.\build_exe.ps1
```
