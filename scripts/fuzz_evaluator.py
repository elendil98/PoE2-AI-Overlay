"""Offline 10,000-item PoE 2 Fuzzer powered by official PathOfBuilding-PoE2 bases & mods (0 AI tokens)."""

from __future__ import annotations

import json
import random
import re
import time
from collections import Counter, defaultdict
from pathlib import Path

import httpx

from poe2_overlay.config import DATA_DIR
from poe2_overlay.core.item_parser import parse_poe2_item
from poe2_overlay.core.local_rules import (
    _RE_SKILL_LEVEL,
    _load_chance_bases,
    evaluate_locally,
)
from poe2_overlay.core.models import ItemRarity, Verdict
from poe2_overlay.core.stat_extractor import (
    extract_item_stats,
    is_offhand_class,
    is_two_handed_weapon,
    is_weapon_class,
)
from poe2_overlay.sync.gear_manager import GearManager

POB2_RAW = "https://raw.githubusercontent.com/PathOfBuildingCommunity/PathOfBuilding-PoE2/dev/src/Data"
CORPUS_CACHE = DATA_DIR / "fuzz_corpus_cache.json"

BASE_FILES = [
    "amulet.lua",
    "axe.lua",
    "belt.lua",
    "body.lua",
    "boots.lua",
    "bow.lua",
    "claw.lua",
    "crossbow.lua",
    "dagger.lua",
    "flail.lua",
    "flask.lua",
    "focus.lua",
    "gloves.lua",
    "helmet.lua",
    "mace.lua",
    "quiver.lua",
    "ring.lua",
    "sceptre.lua",
    "shield.lua",
    "spear.lua",
    "staff.lua",
    "sword.lua",
    "talisman.lua",
    "traptool.lua",
    "wand.lua",
]

# Map PoB2 (type, subType, baseName) -> real in-game PoE 2 Item Class string
def _to_ingame_item_class(pob_type: str, sub_type: str, base_name: str) -> str:
    t = pob_type.strip()
    st = sub_type.strip()
    bn = base_name.lower()
    if t == "Shield":
        if "buckler" in bn or st == "Evasion":
            return "Bucklers"
        if "targe" in bn or st == "Armour/Evasion":
            return "Targes"
        if "crest" in bn or st == "Armour/Energy Shield":
            return "Crest Shields"
        if "tower" in bn or st == "Armour":
            return "Tower Shields"
        return "Shields"
    if t == "Staff":
        return "Quarterstaves" if st == "Warstaff" else "Staves"
    if t == "Flask":
        return "Mana Flasks" if st == "Mana" else "Life Flasks"
    if t == "Charm":
        return "Charms"
    if t == "Focus":
        return "Foci"
    plural_map = {
        "Amulet": "Amulets",
        "Belt": "Belts",
        "Body Armour": "Body Armours",
        "Boots": "Boots",
        "Bow": "Bows",
        "Claw": "Claws",
        "Crossbow": "Crossbows",
        "Dagger": "Daggers",
        "Flail": "Flails",
        "Gloves": "Gloves",
        "Helmet": "Helmets",
        "One Hand Axe": "One Hand Axes",
        "Two Hand Axe": "Two Hand Axes",
        "One Hand Mace": "One Hand Maces",
        "Two Hand Mace": "Two Hand Maces",
        "One Hand Sword": "One Hand Swords",
        "Two Hand Sword": "Two Hand Swords",
        "Quiver": "Quivers",
        "Ring": "Rings",
        "Sceptre": "Sceptres",
        "Spear": "Spears",
        "Talisman": "Talismans",
        "Trap": "Traps",
        "Wand": "Wands",
    }
    return plural_map.get(t, f"{t}s")


def _load_or_fetch_corpus() -> dict:
    if CORPUS_CACHE.exists():
        return json.loads(CORPUS_CACHE.read_text(encoding="utf-8"))

    print("Fetching official PoE 2 bases & mods from PathOfBuilding-PoE2...")
    bases: list[dict] = []
    re_entry = re.compile(r'itemBases\["([^"]+)"\]\s*=\s*\{(.*?)\n\}', re.DOTALL)
    re_type = re.compile(r'type\s*=\s*"([^"]+)"')
    re_sub = re.compile(r'subType\s*=\s*"([^"]+)"')
    re_imp = re.compile(r'implicit\s*=\s*"([^"]+)"')
    re_lvl = re.compile(r'level\s*=\s*(\d+)')
    re_pmin = re.compile(r'PhysicalMin\s*=\s*(\d+)')
    re_pmax = re.compile(r'PhysicalMax\s*=\s*(\d+)')
    re_aps = re.compile(r'AttackRateBase\s*=\s*([\d.]+)')
    re_arm = re.compile(r'Armour\s*=\s*(\d+)')
    re_eva = re.compile(r'Evasion\s*=\s*(\d+)')
    re_es = re.compile(r'EnergyShield\s*=\s*(\d+)')
    re_sp = re.compile(r'Spirit\s*=\s*(\d+)')

    with httpx.Client(timeout=15.0) as client:
        for fname in BASE_FILES:
            resp = client.get(f"{POB2_RAW}/Bases/{fname}")
            if resp.status_code != 200:
                continue
            for m in re_entry.finditer(resp.text):
                bname, body = m.group(1), m.group(2)
                tm = re_type.search(body)
                if not tm:
                    continue
                pob_type = tm.group(1)
                sub_type = re_sub.search(body).group(1) if re_sub.search(body) else ""
                item_cls = _to_ingame_item_class(pob_type, sub_type, bname)
                bases.append(
                    {
                        "name": bname,
                        "item_class": item_cls,
                        "implicit": re_imp.search(body).group(1).replace("\\n", "\n") if re_imp.search(body) else "",
                        "req_lvl": int(re_lvl.search(body).group(1)) if re_lvl.search(body) else 1,
                        "pmin": int(re_pmin.search(body).group(1)) if re_pmin.search(body) else 0,
                        "pmax": int(re_pmax.search(body).group(1)) if re_pmax.search(body) else 0,
                        "aps": float(re_aps.search(body).group(1)) if re_aps.search(body) else 0.0,
                        "armour": int(re_arm.search(body).group(1)) if re_arm.search(body) else 0,
                        "evasion": int(re_eva.search(body).group(1)) if re_eva.search(body) else 0,
                        "es": int(re_es.search(body).group(1)) if re_es.search(body) else 0,
                        "spirit": int(re_sp.search(body).group(1)) if re_sp.search(body) else 0,
                    }
                )

        # Fetch real PoE 2 explicit mod lines from ModItem.lua
        mod_resp = client.get(f"{POB2_RAW}/ModItem.lua")
        real_mods: list[str] = []
        if mod_resp.status_code == 200:
            # Extract quoted mod strings inside ModItem.lua entries (lines like "+#(20-30) to maximum Life" or "(15-25)% increased ...")
            for m in re.finditer(r'\[\d+\]\s*=\s*\{[^}]*?"([^"]{8,95})"', mod_resp.text):
                line = m.group(1)
                if any(ch in line for ch in ("(", "+", "%")) and "{" not in line and "\\" not in line:
                    real_mods.append(line)

    # Deduplicate and instantiate concrete numbers for (min-max) ranges
    unique_mods = list(dict.fromkeys(real_mods))
    corpus = {"bases": bases, "mods": unique_mods}
    CORPUS_CACHE.parent.mkdir(parents=True, exist_ok=True)
    CORPUS_CACHE.write_text(json.dumps(corpus), encoding="utf-8")
    print(f"Cached {len(bases)} official PoE 2 bases and {len(unique_mods)} real mod templates.")
    return corpus


_RE_RANGE = re.compile(r"\((\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)\)")


def _instantiate_mod(template: str, rng: random.Random) -> str:
    def _repl(m: re.Match) -> str:
        lo, hi = float(m.group(1)), float(m.group(2))
        if lo > hi:
            lo, hi = hi, lo
        if lo.is_integer() and hi.is_integer():
            return str(rng.randint(int(lo), int(hi)))
        return f"{rng.uniform(lo, hi):.1f}"

    return _RE_RANGE.sub(_repl, template)


_PREFIX_NAMES = ["Vortex", "Carrion", "Hypnotic", "Dread", "Blight", "Agony", "Gloom", "Tempest", "Miracle", "Doom"]
_SUFFIX_NAMES = ["Edge", "Bane", "Aegis", "Song", "Wing", "Chant", "Loop", "Bind", "Hide", "Roar"]


def _generate_clipboard_item(base: dict, mod_pool: list[str], rng: random.Random, idx: int) -> tuple[str, dict]:
    cls = base["item_class"]
    bname = base["name"]

    # Rarity distribution: Flasks/Charms are Normal/Magic/Unique in PoE 2; gear includes Rare
    r_roll = rng.random()
    if cls in ("Life Flasks", "Mana Flasks", "Charms"):
        rarity = "Normal" if r_roll < 0.25 else ("Magic" if r_roll < 0.90 else "Unique")
    elif r_roll < 0.12:
        rarity = "Normal"
    elif r_roll < 0.32:
        rarity = "Magic"
    elif r_roll < 0.92:
        rarity = "Rare"
    else:
        rarity = "Unique"

    lo_lvl = min(84, max(1, base["req_lvl"]))
    hi_lvl = max(lo_lvl, min(84, max(45, lo_lvl + 25)))
    ilvl = rng.randint(lo_lvl, hi_lvl)
    quality = rng.choice([0, 0, 0, 0, 5, 10, 15, 20])
    sockets = rng.choice([0, 0, 0, 0, 0, 1, 2]) if cls not in ("Rings", "Amulets", "Belts", "Life Flasks", "Mana Flasks", "Charms") else 0
    corrupted = rng.random() < 0.06
    unidentified = rarity in ("Rare", "Unique") and rng.random() < 0.03
    advanced_fmt = rng.random() < 0.45

    lines = [f"Item Class: {cls}", f"Rarity: {rarity}"]
    if rarity in ("Rare", "Unique"):
        lines.append(f"{rng.choice(_PREFIX_NAMES)} {rng.choice(_SUFFIX_NAMES)} {idx % 97}")
        lines.append(bname)
    elif rarity == "Magic":
        lines.append(f"Stout {bname} of the Fox")
    else:
        lines.append(bname)
    lines.append("--------")

    if quality > 0:
        lines.append(f"Quality: +{quality}% (augmented)")
    if base["pmax"] > 0:
        mult = rng.uniform(1.0, 2.2) if rarity != "Normal" else 1.0
        pmin = int(base["pmin"] * mult)
        pmax = max(pmin + 1, int(base["pmax"] * mult))
        lines.append(f"Physical Damage: {pmin}-{pmax} (augmented)")
        if rarity != "Normal" and rng.random() < 0.4:
            lmin = rng.randint(5, 35)
            lmax = rng.randint(lmin + 10, 110)
            lines.append(f"Elemental Damage: {lmin}-{lmax} (augmented)")
        lines.append(f"Attacks per Second: {base['aps']:.2f}")
    if base["armour"] > 0:
        lines.append(f"Armour: {int(base['armour'] * rng.uniform(1.0, 1.8))}")
    if base["evasion"] > 0:
        lines.append(f"Evasion Rating: {int(base['evasion'] * rng.uniform(1.0, 1.8))}")
    if base["es"] > 0:
        lines.append(f"Energy Shield: {int(base['es'] * rng.uniform(1.0, 1.8))}")
    if base["spirit"] > 0:
        sp = base["spirit"]
        if rarity != "Normal" and rng.random() < 0.35:
            sp = int(sp * rng.uniform(1.15, 1.85))
        lines.append(f"Spirit: {sp}")
    if sockets > 0:
        lines.append("Sockets: " + " ".join(["S"] * sockets))
    lines.append("--------")

    lines.append("Requirements:")
    lines.append(f"Level: {base['req_lvl']}")
    if rng.random() < 0.6:
        lines.append(f"Str: {rng.randint(15, 110)}")
    if rng.random() < 0.6:
        lines.append(f"Dex: {rng.randint(15, 110)}")
    lines.append("--------")
    lines.append(f"Item Level: {ilvl}")

    if base["implicit"]:
        lines.append("--------")
        for imp_line in base["implicit"].splitlines():
            lines.append(f"{_instantiate_mod(imp_line, rng)} (implicit)")

    if unidentified:
        lines.append("--------")
        lines.append("Unidentified")
    elif rarity != "Normal":
        n_mods = rng.randint(1, 2) if rarity == "Magic" else rng.randint(3, 6)
        lines.append("--------")
        for mi in range(n_mods):
            mod_text = _instantiate_mod(rng.choice(mod_pool), rng)
            if advanced_fmt:
                kind = "Prefix" if mi < (n_mods + 1) // 2 else "Suffix"
                tier = rng.randint(1, 9)
                lines.append(f'{{ {kind} Modifier "Fuzz" (Tier: {tier}) — Tag }}')
            lines.append(mod_text)

    if corrupted:
        lines.append("--------")
        lines.append("Corrupted")

    meta = {
        "rarity": rarity,
        "cls": cls,
        "base": bname,
        "sockets": sockets,
        "quality": quality,
        "corrupted": corrupted,
        "unidentified": unidentified,
    }
    return "\n".join(lines), meta


def run_fuzz(count: int = 10000) -> None:
    corpus = _load_or_fetch_corpus()
    bases = list(corpus["bases"])
    # Also include real display names for white chance bases so Invariant 3 is exercised heavily
    for cb_name, cb_cls in (
        ("Heavy Belt", "Belts"),
        ("Utility Belt", "Belts"),
        ("Stellar Amulet", "Amulets"),
        ("Sapphire Ring", "Rings"),
        ("Gold Ring", "Rings"),
        ("Dualstring Bow", "Bows"),
    ):
        bases.append(
            {
                "name": cb_name,
                "item_class": cb_cls,
                "implicit": "",
                "req_lvl": 50,
                "pmin": 0,
                "pmax": 0,
                "aps": 0.0,
                "armour": 0,
                "evasion": 0,
                "es": 0,
                "spirit": 0,
            }
        )
    mod_pool = corpus["mods"]
    chance_bases = _load_chance_bases()

    gm = GearManager(active_profile="Dervorin")
    profile = gm.profile
    gear = gm.gear
    assert profile is not None, "Dervorin profile not found!"
    w1_eq = gear.slots.get("Weapon 1")
    w1_cls = w1_eq.item.item_class.lower() if w1_eq else ""

    # 1. Audit real PoE 2 +Level of Skills templates against our _RE_SKILL_LEVEL regex
    unmatched_skill_mods: list[str] = []
    for tmpl in mod_pool:
        if "to level of all" in tmpl.lower() and "skills" in tmpl.lower():
            sample = _instantiate_mod(tmpl, random.Random(42))
            if not _RE_SKILL_LEVEL.search(sample):
                unmatched_skill_mods.append(sample)

    rng = random.Random(20261214)
    t0 = time.monotonic()

    parse_failures = 0
    non_equippable_failures: list[str] = []
    invariant_violations: list[str] = []
    verdict_counts: Counter[str] = Counter()
    class_totals: Counter[str] = Counter()
    class_ai_escalations: Counter[str] = Counter()
    class_ai_non_unique: Counter[str] = Counter()
    class_non_unique_totals: Counter[str] = Counter()
    ai_reasons: Counter[str] = Counter()

    for i in range(count):
        base = rng.choice(bases)
        raw, meta = _generate_clipboard_item(base, mod_pool, rng, i)
        item = parse_poe2_item(raw)
        if item is None:
            parse_failures += 1
            continue

        dec = evaluate_locally(item, profile, gear)
        v = dec.result.verdict
        verdict_counts[v.value] += 1
        cls = item.item_class
        class_totals[cls] += 1
        if dec.needs_ai:
            class_ai_escalations[cls] += 1
            ai_reasons[f"{cls} [{item.rarity.value}] -> {dec.result.trade_hint or dec.result.comparison_badge or dec.result.summary[:45]}"] += 1
        if item.rarity != ItemRarity.UNIQUE:
            class_non_unique_totals[cls] += 1
            if dec.needs_ai:
                class_ai_non_unique[cls] += 1

        # Invariant 1: No real equippable base should ever return "non-equippable gear slot"
        if "non-equippable gear slot" in dec.result.summary.lower():
            non_equippable_failures.append(f"{cls} ({meta['base']})")

        # Invariant 2: Wrong martial weapon class or off-hand with 2H must NEVER return EQUIP
        cls_low = cls.lower()
        if v == Verdict.EQUIP and not meta["unidentified"]:
            if w1_cls and is_weapon_class(cls_low) and is_weapon_class(w1_cls) and cls_low != w1_cls:
                invariant_violations.append(f"FALSE EQUIP wrong martial weapon: {cls} ({meta['base']})")
            if w1_cls and is_two_handed_weapon(w1_cls) and is_offhand_class(cls_low):
                invariant_violations.append(f"FALSE EQUIP offhand with 2H: {cls} ({meta['base']})")

        # Invariant 3: Normal non-corrupted chance base must ALWAYS be TRADE (0 tokens)
        if (
            meta["rarity"] == "Normal"
            and not meta["corrupted"]
            and meta["base"].lower() in chance_bases
            and v != Verdict.TRADE
        ):
            invariant_violations.append(f"MISSED CHANCE BASE: {meta['base']} -> {v.value}")

        # Invariant 4: Discarded item with sockets or quality must be SALVAGE (not SELL/DISENCHANT)
        if v in (Verdict.SELL, Verdict.DISENCHANT) and (meta["sockets"] > 0 or meta["quality"] > 0):
            invariant_violations.append(
                f"DISPOSAL BUG (has {meta['sockets']}s/{meta['quality']}q): {cls} {meta['base']} -> {v.value}"
            )

    elapsed = time.monotonic() - t0
    total_ai = sum(class_ai_escalations.values())
    non_uniq_ai = sum(class_ai_non_unique.values())
    non_uniq_tot = sum(class_non_unique_totals.values())

    print(f"\n=== PoE 2 10,000-ITEM FUZZ REPORT ({elapsed:.2f}s, 0 tokens) ===")
    print(f"Profile: Dervorin (Weapon 1: {w1_eq.item.item_class if w1_eq else 'None'})")
    print(f"Parse failures: {parse_failures} / {count}")
    print(f"Non-equippable false hits: {len(non_equippable_failures)}")
    if non_equippable_failures:
        print("  Samples:", Counter(non_equippable_failures).most_common(10))
    print(f"Invariant violations: {len(invariant_violations)}")
    for vmsg in invariant_violations[:15]:
        print("  VIOLATION:", vmsg)

    print("\nVerdict distribution:")
    for k, val in verdict_counts.most_common():
        print(f"  {k:22s}: {val:5d} ({val * 100.0 / count:5.1f}%)")

    print(
        f"\nAI Escalation Rate: {total_ai}/{count} ({total_ai * 100.0 / count:.1f}% overall | "
        f"{non_uniq_ai}/{non_uniq_tot} = {non_uniq_ai * 100.0 / max(1, non_uniq_tot):.1f}% excluding Uniques)"
    )
    print("\nHighest AI Escalation Classes (excluding Uniques):")
    rates = []
    for cls, tot in class_non_unique_totals.items():
        esc = class_ai_non_unique[cls]
        rates.append((esc / max(1, tot), esc, tot, cls))
    for rate, esc, tot, cls in sorted(rates, reverse=True)[:10]:
        print(f"  {cls:20s}: {esc:4d}/{tot:4d} ({rate * 100:5.1f}%)")

    print("\nTop AI escalation reasons:")
    for reason, cnt in ai_reasons.most_common(10):
        print(f"  {cnt:4d}x  {reason}")

    print(f"\nUnmatched '+X to Level of all ... Skills' real PoE 2 mods ({len(unmatched_skill_mods)}):")
    for m in unmatched_skill_mods[:15]:
        print(f"  - {m}")


if __name__ == "__main__":
    run_fuzz(10000)
