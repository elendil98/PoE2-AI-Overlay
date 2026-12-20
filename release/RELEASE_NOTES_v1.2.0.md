# PoE2 AI-Overlay v1.2.0

Introduces the 5-sub-tab **Build & Guides** dashboard, **Act 1–5 Quest Rewards** tracking, class-aware **Passive Tree Diff & AI Progression Roadmap**, dual **`vs Equip` / `vs Build`** scoring, and a streamlined **`poe.ninja` → `Paste PoB Code`** import workflow.

---

## Highlights & New Features

- **5-Sub-Tab `Build & Guides` Dashboard:**
  - **`Overview`:** KPI summary cards, quick Build Import card, and `Sync Tree DB` with inline status feedback.
  - **`Skills`:** Full-width Core Skills selector with automatic **Support Gem** filtering during PoB2 imports (`support="true"`, `Support*` IDs, and known support names).
  - **`Guides & AI`:** Balanced 2-column layout for reference URLs and AI Blueprint synthesis (`vs Build` scoring targets).
  - **`Tree Roadmap`:** Full-width Passive Tree Diff and AI Progression Roadmap plus the Local Passive Tree view.
  - **`Quests`:** Act 1–5 permanent campaign reward tracker.
- **Act 1–5 Quest Rewards Tracker:**
  - Tracks all 16 official permanent rewards (9 fixed + 7 choice quests).
  - Choice dropdowns display `<Choice Name> — <effect>` and update row stats and bottom totals in real time before saving.
  - **`Save Quests`** shows a brief `✓ Saved` confirmation (auto-reset after 2s or on next edit), marks **Home → Profile Readiness** as `[OK]`, and passes a non-double-counted summary to AI alongside PoB2 `<PlayerStat>` values.
- **Class-Aware Passive Tree Diff & AI Progression Roadmap:**
  - Resolves `isSwitchable=true` passive nodes per character class (e.g. *Armed to the Teeth* for Duelist instead of the base *Ricochet* variant), using `poe2_keystones.json` and `poe2_notables.json` bundled directly in the release package.
  - Separates nodes into **`TO ADD`**, **`TO REMOVE (Respec)`**, and **`OPTIONAL / LONG-TERM / TRANSITIONAL`**, accounting for tree travel distance / anoint candidates and hybrid multi-stat nodes.
  - Automatic post-parse guardrail moves contradictory `to_remove` entries (such as *Iron Reflexes* marked as worth keeping) into `optional`.
- **Streamlined `poe.ninja` → `Paste PoB Code` Workflow:**
  - Added per-profile `poeninja_url` with an **`Open Link`** button in both **My Gear** and **Build & Guides → Overview**.
  - Open your character page in the browser, copy the Path of Building 2 code, and click **`Paste PoB Code`** (with clean validation and fallback dialog for non-ASCII / invalid clipboard content).
  - Direct HTTP auto-sync to `poe.ninja` has been removed from the UI and background timers due to Cloudflare restrictions.
- **Dual Scoring (`vs Equip` & `vs Build`), Readiness & In-App Guide:**
  - Popups and HUD display separate **`vs Equip`** and **`vs Build`** deltas with the key matching stats.
  - Added **Home → Profile Readiness** checklist, contextual tooltips, and an updated in-app **`Guide`** tab.
- **Evaluation Rules (`RULES_VERSION v11`):**
  - Tighter Boots Movement Speed guardrail (flags `>= 10%` MS loss without compensating value) and hybrid defense base filtering for `CRAFT / REGAL`.
  - Complete **`Bejewelled`** item handling (suppresses `Artificer's Orb` / Rune socket advice on items that cannot be socketed).
  - Automatic cache invalidation when `RULES_VERSION` advances.

---

## Windows Quick Start

1. Download **`PoE2-AI-Overlay-v1.2.0-win64.zip`** and extract it to a folder (e.g. `C:\Tools\PoE2-AI-Overlay\`).
2. Run **`PoE2-AI-Overlay.exe`**.
3. Open **Settings**, paste your personal **Gemini API Key** (optional — Tier 1 local rules work offline), click **`Refresh Models`**, **`Test Connection`**, and **`Save Settings`**.
4. In **My Gear** (or **Build & Guides → Overview**), save your `poe.ninja` link, click **`Open Link`** to copy your PoB2 code, and click **`Paste PoB Code`**.
5. Configure your Act 1–5 choices in **Build & Guides → Quests** and press **`F5`** on any item in Path of Exile 2 (*Windowed Fullscreen*).

> **Upgrading from v1.1.0:** Keep your existing `.env` and `data/` folder next to the new `PoE2-AI-Overlay.exe` to preserve your profiles and settings.

---

## Verification

Verify the archive integrity against **`SHA256SUMS.txt`**:

```powershell
Get-FileHash .\PoE2-AI-Overlay-v1.2.0-win64.zip -Algorithm SHA256
```

Expected SHA-256:
```text
36c2f2d50382b7ab2c3f8300d06831820e47cb01a0cb53dc6dbb9175f989d9ef  PoE2-AI-Overlay-v1.2.0-win64.zip
```
