"""Build Advisor: search similar PoE 2 builds & synthesize a local BuildBlueprint via Gemini Grounding."""

from __future__ import annotations

import json
import logging
import re
from typing import Optional
from urllib.parse import quote_plus, urlparse

from google.genai import types
import httpx
from pydantic import BaseModel, Field

from poe2_overlay.ai.gemini_provider import create_gemini_client
from poe2_overlay.ai.prompts import (
    PROGRESSION_ROADMAP_SYSTEM_PROMPT,
    build_progression_roadmap_payload,
)
from poe2_overlay.core.models import (
    BuildBlueprint,
    BuildProfile,
    BuildTraits,
    CharacterSummary,
    EquippedGearState,
    GuidanceMode,
    RecommendedPassiveNode,
    ReferenceBuild,
)
from poe2_overlay.tree_diff import PassiveTreeDiff
from poe2_overlay.sync.passive_tree_db import (
    PassiveNotable,
    find_relevant_notables,
    load_passive_tree_db,
    sync_passive_tree_db,
)

logger = logging.getLogger("poe2_overlay")

WEAPON_STYLE_OPTIONS: list[str] = [
    "Two-Handed",
    "One-Handed + Shield",
    "Dual Wield",
    "Bow / Crossbow",
    "Caster / Staff",
]

MAX_REFS_BY_MODE: dict[GuidanceMode, int] = {
    "strict": 1,
    "flexible": 3,
}


def url_to_reference_build(url: str) -> ReferenceBuild:
    """Create a ReferenceBuild from a pasted build guide URL with a readable title."""
    clean = url.strip()
    if not clean.startswith(("http://", "https://")):
        raise ValueError("Please enter a valid http:// or https:// build URL.")
    parsed = urlparse(clean)
    host = parsed.netloc.lower().removeprefix("www.")
    slug = parsed.path.rstrip("/").rsplit("/", 1)[-1]
    title = re.sub(r"[-_]+", " ", slug).strip().title() or host
    return ReferenceBuild(title=title, url=clean, source=host, summary="")


def _extract_json_object(text: str) -> dict:
    """Extract the first JSON object from a Gemini response (handles markdown code fences)."""
    raw = text.strip()
    if "```" in raw:
        m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.DOTALL)
        if m:
            raw = m.group(1)
    start = raw.find("{")
    end = raw.rfind("}")
    if start >= 0 and end > start:
        return json.loads(raw[start : end + 1])
    raise ValueError("Could not parse JSON from Gemini response.")


def _fetch_page_snippet(url: str, max_chars: int = 1800) -> str:
    """Best-effort lightweight fetch of a build guide page's title/meta/text (0 AI quota)."""
    try:
        resp = httpx.get(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
            timeout=6.0,
            follow_redirects=True,
        )
        if resp.status_code != 200:
            return ""
        html = resp.text
        title_m = re.search(r"<title[^>]*>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
        meta_m = re.search(
            r'<meta[^>]+name=["\']description["\'][^>]+content=["\'](.*?)["\']',
            html,
            re.IGNORECASE,
        )
        parts: list[str] = []
        if title_m:
            parts.append("Title: " + re.sub(r"\s+", " ", title_m.group(1)).strip())
        if meta_m:
            parts.append("Desc: " + re.sub(r"\s+", " ", meta_m.group(1)).strip())
        return " | ".join(parts)[:max_chars]
    except Exception:
        return ""


def _fallback_curated_search_links(
    char_class: str,
    ascendancy: str,
    core_skills: list[str],
) -> list[ReferenceBuild]:
    """Direct browser search links when Gemini Google Search Grounding quota is not enabled."""
    query = " ".join(x for x in [ascendancy or char_class, *core_skills[:2]] if x).strip()
    q_enc = quote_plus(query or "Path of Exile 2 Duelist")
    google_q = quote_plus(f"Path of Exile 2 {query} build guide site:mobalytics.gg OR site:maxroll.gg")
    return [
        ReferenceBuild(
            title=f"Google Search — PoE 2 {query} Guides",
            url=f"https://www.google.com/search?q={google_q}",
            source="google.com",
            summary="Opens real Mobalytics & Maxroll guides for your exact skills — copy a guide URL and paste it above.",
            is_directory=True,
        ),
        ReferenceBuild(
            title=f"Mobalytics PoE 2 Directory — {query}",
            url=f"https://mobalytics.gg/poe-2/builds?q={q_enc}",
            source="mobalytics.gg",
            summary="Browse Mobalytics PoE 2 builds matching your class & core skills.",
            is_directory=True,
        ),
        ReferenceBuild(
            title=f"poe.ninja PoE 2 Ladder — {ascendancy or char_class}",
            url=f"https://poe.ninja/poe2/builds?class={quote_plus(ascendancy or char_class)}",
            source="poe.ninja",
            summary="Inspect live ladder builds playing your ascendancy.",
            is_directory=True,
        ),
    ]
def _extract_grounding_links(response) -> list[tuple[str, str]]:
    """Extract verified (title, uri) pairs from Gemini Google Search grounding metadata."""
    links: list[tuple[str, str]] = []
    seen: set[str] = set()
    candidates = getattr(response, "candidates", None) or []
    for cand in candidates:
        gm = getattr(cand, "grounding_metadata", None)
        if not gm:
            continue
        chunks = getattr(gm, "grounding_chunks", None) or []
        for ch in chunks:
            web = getattr(ch, "web", None)
            if not web:
                continue
            uri = getattr(web, "uri", "") or ""
            title = getattr(web, "title", "") or ""
            if uri and uri not in seen:
                seen.add(uri)
                links.append((title, uri))
    return links


def search_similar_builds(
    char_class: str,
    ascendancy: str,
    core_skills: list[str],
    api_key: str,
    model: str = "gemini-3.5-flash-lite",
) -> list[ReferenceBuild]:
    """Search online for 3-5 similar Path of Exile 2 builds using Gemini Google Search Grounding."""
    if not api_key:
        raise ValueError("Please configure your Gemini API Key in Settings first.")

    skills_str = ", ".join(core_skills[:5]) if core_skills else "melee"
    asc_str = f" ({ascendancy})" if ascendancy else ""

    prompt = (
        f"Search for 4 real Path of Exile 2 build guides for {char_class}{asc_str} "
        f"using {skills_str} on mobalytics.gg, maxroll.gg, poe.ninja, or icy-veins.com. "
        "Return ONLY valid JSON: "
        '{"builds":[{"title":"Build guide title","url":"exact URL","source":"domain","summary":"1 short sentence in English"}]}.'
    )

    client = create_gemini_client(api_key=api_key, timeout_seconds=18.0)
    try:
        response = client.models.generate_content(
            model=model,
            contents=prompt,
            config=types.GenerateContentConfig(
                tools=[types.Tool(google_search=types.GoogleSearch())],
                thinking_config=types.ThinkingConfig(
                    thinking_level=types.ThinkingLevel.MINIMAL
                ),
                temperature=0.2,
                max_output_tokens=600,
            ),
        )
    except Exception as exc:
        if "429" in str(exc) or "RESOURCE_EXHAUSTED" in str(exc):
            return _fallback_curated_search_links(char_class, ascendancy, core_skills)
        raise

    results: list[ReferenceBuild] = []
    seen_urls: set[str] = set()

    # 1. Try structured JSON entries from response text
    try:
        data = _extract_json_object(response.text or "")
        for entry in data.get("builds", []):
            url = str(entry.get("url", "")).strip()
            title = str(entry.get("title", "")).strip()
            if not url.startswith(("http://", "https://")) or url in seen_urls:
                continue
            seen_urls.add(url)
            host = urlparse(url).netloc.lower().removeprefix("www.")
            results.append(
                ReferenceBuild(
                    title=title or host,
                    url=url,
                    source=str(entry.get("source", "")).strip() or host,
                    summary=str(entry.get("summary", "")).strip(),
                )
            )
    except (json.JSONDecodeError, ValueError, TypeError, KeyError) as exc:
        logger.debug("Grounded build search JSON parse fallback: %s", exc)

    # 2. Supplement with verified Google Search grounding chunks if fewer than 3 found
    if len(results) < 3:
        for title, uri in _extract_grounding_links(response):
            if uri in seen_urls:
                continue
            seen_urls.add(uri)
            host = urlparse(uri).netloc.lower().removeprefix("www.")
            results.append(
                ReferenceBuild(
                    title=title or host,
                    url=uri,
                    source=host,
                    summary="Found via Google Search for your class & core skills.",
                )
            )
            if len(results) >= 5:
                break

    return results[:5]


def synthesize_blueprint(
    mode: GuidanceMode,
    core_skills: list[str],
    reference_builds: list[ReferenceBuild],
    character: Optional[CharacterSummary],
    api_key: str,
    model: str = "gemini-3.5-flash-lite",
    user_traits: Optional[BuildTraits] = None,
) -> BuildBlueprint:
    """One-time Gemini synthesis of reference build guide(s) into a compact local BuildBlueprint."""
    if not api_key:
        raise ValueError("Please configure your Gemini API Key in Settings first.")

    max_refs = MAX_REFS_BY_MODE[mode]
    trimmed_refs = reference_builds[:max_refs]
    if mode == "strict" and not trimmed_refs:
        raise ValueError("Strict mode requires 1 reference build URL.")

    char_lvl = character.level if character else 1
    stage_note = (
        "EARLY CAMPAIGN (Acts 1-3): recommend accessible leveling affixes, base weapon DPS, movement speed, and life/res — NOT expensive endgame-only Uniques."
        if char_lvl <= 45
        else (
            "LATE CAMPAIGN / CRUEL: focus on capping elemental resistances, reliable weapon upgrades, and accessible leveling/midgame Uniques."
            if char_lvl <= 64
            else "ENDGAME / MAPS: focus on high-tier affixes, full elemental + chaos resistance caps, and endgame build-defining Uniques."
        )
    )
    char_desc = (
        f"{character.char_class} ({character.ascendancy}) Level {character.level} — {stage_note}"
        if character
        else "Path of Exile 2 character"
    )
    skills_txt = ", ".join(core_skills) if core_skills else "player's chosen skills"
    ref_lines: list[str] = []
    for r in trimmed_refs:
        snippet = _fetch_page_snippet(r.url)
        extra = f" ({snippet})" if snippet else ""
        ref_lines.append(f"- {r.title}: {r.url}{extra}")
    refs_txt = "\n".join(ref_lines) or "None (use core skills)"

    mode_instruction = (
        "STRICT MODE: Follow the single reference build closely for weapon type, affixes per slot, key uniques, and passive priorities."
        if mode == "strict"
        else "FLEXIBLE MODE: Use the reference build(s) as inspiration centered around the player's core skills, leaving room for flexible hybrid upgrades."
    )

    constraints_block = ""
    if user_traits is not None:
        keep_tags = user_traits.damage_types + user_traits.ailments + user_traits.defenses
        excl = user_traits.excluded_traits
        constraints_block = (
            "\nHARD USER PREFERENCES (MUST OBEY — override reference guides if they conflict):\n"
            f"- Weapon Style MUST be: {user_traits.weapon_style}\n"
            + (f"- Keep & focus on: {', '.join(keep_tags)}\n" if keep_tags else "")
            + (
                f"- STRICTLY EXCLUDE (do NOT suggest in passive priorities or slot affixes): {', '.join(excl)}\n"
                if excl
                else ""
            )
        )

    # Load official PoE 2 Passive Tree DB (auto-sync once if missing) for zero-hallucination RAG
    tree_db = load_passive_tree_db()
    if tree_db is None:
        try:
            tree_db = sync_passive_tree_db()
        except Exception:
            tree_db = None

    candidate_notables: list[PassiveNotable] = []
    if tree_db is not None and tree_db.notables:
        candidate_notables = find_relevant_notables(
            tree_db, core_skills=core_skills, traits=user_traits, limit=30
        )

    notables_prompt_block = ""
    if candidate_notables:
        cand_lines = [
            f"- {n.name} ({n.region}): {'; '.join(n.stats[:2])}"
            for n in candidate_notables
        ]
        notables_prompt_block = (
            "\nVERIFIED POE 2 PASSIVE NOTABLES (you MUST choose 'verified_notables' ONLY by exact name from this list — NEVER invent any other node name!):\n"
            + "\n".join(cand_lines)
            + "\n"
        )

    prompt = (
        f"You are a Path of Exile 2 build architect. Analyze the following build guide(s) for {char_desc}.\n"
        f"{mode_instruction}\n"
        f"Core skills: {skills_txt}\n"
        f"Reference builds:\n{refs_txt}\n"
        f"{constraints_block}"
        f"{notables_prompt_block}\n"
        "Return ONLY valid JSON with these exact keys:\n"
        '{"summary":"2 concise sentences describing the build plan in English",'
        '"build_traits":{"weapon_style":"One of: Two-Handed | One-Handed + Shield | Dual Wield | Bow / Crossbow | Caster / Staff",'
        '"damage_types":["e.g. Physical, Lightning"],'
        '"ailments":["e.g. Electrocute, Shock, Bleed"],'
        '"defenses":["e.g. Life, Armour, Evasion"]},'
        '"passive_priorities":["4-5 high-level passive tree directions in plain English (Path of Exile 2 ONLY)"],'
        '"verified_notables":["5-6 EXACT node names copied verbatim from VERIFIED POE 2 PASSIVE NOTABLES above"],'
        '"key_passive_nodes":["4-5 exact in-game Passive Tree SEARCH KEYWORDS e.g. \'Two Handed — 2H damage clusters\', \'Sword — Sword & Ready Stance clusters\'"],'
        '"slot_targets":{"Weapon 1":["3-4 short target affixes"],"Body Armour":[...],"Helmet":[...],"Gloves":[...],"Boots":[...],"Amulet":[...],"Ring 1":[...],"Belt":[...]},'
        '"key_uniques":["0-3 notable unique items if relevant"],'
        '"recommended_weights":{"weapon_pdps":0.0-1.0,"weapon_lightning_dps":0.0-1.0,"attack_speed":0.0-1.0,"electrocute_buildup":0.0-1.0,"melee_skill_levels":0.0-1.0,"max_life":0.0-1.0,"evasion":0.0-1.0,"armour":0.0-1.0,"energy_shield":0.0-1.0,"fire_res":0.0-1.0,"cold_res":0.0-1.0,"lightning_res":0.0-1.0,"chaos_res":0.0-1.0,"movement_speed":0.0-1.0}}'
    )

    client = create_gemini_client(api_key=api_key, timeout_seconds=18.0)
    models_to_try = [model]
    if model == "gemini-3.5-flash-lite":
        models_to_try.append("gemini-3.5-flash")

    response = None
    last_exc: Exception | None = None
    for m_name in models_to_try:
        try:
            response = client.models.generate_content(
                model=m_name,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    thinking_config=types.ThinkingConfig(
                        thinking_level=types.ThinkingLevel.MINIMAL
                    ),
                    temperature=0.2,
                    max_output_tokens=1000,
                ),
            )
            break
        except Exception as exc:
            last_exc = exc
            if "503" in str(exc) or "UNAVAILABLE" in str(exc):
                continue
            raise
    if response is None:
        raise last_exc or RuntimeError("Gemini synthesis failed.")

    data = _extract_json_object(response.text or "")

    clean_weights: dict[str, float] = {}
    for k, v in (data.get("recommended_weights") or {}).items():
        try:
            clean_weights[str(k)] = max(0.0, min(1.0, float(v)))
        except (TypeError, ValueError):
            pass

    clean_targets: dict[str, list[str]] = {}
    for slot, mods in (data.get("slot_targets") or {}).items():
        if isinstance(mods, list):
            cleaned = [str(m).strip() for m in mods if str(m).strip()][:4]
            if cleaned:
                clean_targets[str(slot)] = cleaned

    raw_traits = data.get("build_traits") or {}
    ws = str(raw_traits.get("weapon_style", "")).strip()
    if user_traits and user_traits.weapon_style:
        ws = user_traits.weapon_style
    elif ws not in WEAPON_STYLE_OPTIONS:
        ws = WEAPON_STYLE_OPTIONS[0]

    def _clean_list(key: str) -> list[str]:
        vals = raw_traits.get(key) or []
        return [str(x).strip() for x in vals if str(x).strip()][:5]

    traits = BuildTraits(
        weapon_style=ws,
        damage_types=_clean_list("damage_types"),
        ailments=_clean_list("ailments"),
        defenses=_clean_list("defenses"),
        excluded_traits=list(user_traits.excluded_traits) if user_traits else [],
    )

    # Strictly post-validate Gemini's chosen notable names against the real PoE 2 Tree DB
    verified_nodes: list[RecommendedPassiveNode] = []
    if tree_db is not None and tree_db.notables:
        by_name = {n.name.lower(): n for n in tree_db.notables}
        seen_names: set[str] = set()
        for raw_pick in data.get("verified_notables") or []:
            pick_str = str(raw_pick).strip()
            match = by_name.get(pick_str.lower())
            if match and match.name.lower() not in seen_names:
                seen_names.add(match.name.lower())
                verified_nodes.append(
                    RecommendedPassiveNode(
                        id=match.id,
                        name=match.name,
                        region=match.region,
                        reason="; ".join(match.stats[:2]),
                    )
                )
        # If Gemini returned fewer than 3 valid matches, top up from our local RAG candidates
        if len(verified_nodes) < 3:
            for cand in candidate_notables:
                if cand.name.lower() not in seen_names:
                    seen_names.add(cand.name.lower())
                    verified_nodes.append(
                        RecommendedPassiveNode(
                            id=cand.id,
                            name=cand.name,
                            region=cand.region,
                            reason="; ".join(cand.stats[:2]),
                        )
                    )
                if len(verified_nodes) >= 5:
                    break

    return BuildBlueprint(
        mode=mode,
        core_skills=list(core_skills),
        reference_builds=trimmed_refs,
        summary=str(data.get("summary", "")).strip(),
        traits=traits,
        passive_priorities=[
            str(p).strip() for p in (data.get("passive_priorities") or []) if str(p).strip()
        ][:6],
        key_passive_nodes=[
            str(n).strip() for n in (data.get("key_passive_nodes") or []) if str(n).strip()
        ][:6],
        verified_notables=verified_nodes[:6],
        slot_targets=clean_targets,
        key_uniques=[
            str(u).strip() for u in (data.get("key_uniques") or []) if str(u).strip()
        ][:4],
        recommended_weights=clean_weights,
    )


class ProgressionNodeAdvice(BaseModel):
    node: str
    priority: str = "medium"
    reason: str = ""


class ProgressionRoadmap(BaseModel):
    summary: str = ""
    to_add: list[ProgressionNodeAdvice] = Field(default_factory=list)
    to_remove: list[ProgressionNodeAdvice] = Field(default_factory=list)
    optional: list[ProgressionNodeAdvice] = Field(default_factory=list)


_CONTRADICTORY_REMOVE_PHRASES = (
    "should not be removed",
    "do not remove",
    "don't remove",
    "do not respec",
    "should be kept",
    "worth keeping",
)


def reconcile_progression_roadmap(roadmap: ProgressionRoadmap) -> ProgressionRoadmap:
    """Move any item in `to_remove` whose reason contradicts removal into `optional` (deduplicated)."""
    kept_remove: list[ProgressionNodeAdvice] = []
    updated_optional = list(roadmap.optional)
    existing_opt = {o.node.strip().lower() for o in updated_optional}

    for item in roadmap.to_remove:
        reason_low = (item.reason or "").lower()
        if any(phrase in reason_low for phrase in _CONTRADICTORY_REMOVE_PHRASES):
            node_key = item.node.strip().lower()
            if node_key not in existing_opt:
                updated_optional.append(item)
                existing_opt.add(node_key)
        else:
            kept_remove.append(item)

    return roadmap.model_copy(
        update={
            "to_remove": kept_remove,
            "optional": updated_optional,
        }
    )


def generate_progression_roadmap(
    *,
    profile: BuildProfile,
    gear: EquippedGearState,
    tree_diff: PassiveTreeDiff,
    api_key: str,
    model: str = "gemini-3.5-flash-lite",
) -> ProgressionRoadmap:
    """Generate a prioritized TO ADD / TO REMOVE / OPTIONAL passive progression roadmap via Gemini."""
    if not api_key.strip():
        raise ValueError("Gemini API Key is required to generate an AI Progression Roadmap.")

    payload_json = build_progression_roadmap_payload(profile, gear, tree_diff)
    client = create_gemini_client(api_key=api_key, timeout_seconds=20.0)
    response = client.models.generate_content(
        model=model,
        contents=[
            types.Content(
                role="user",
                parts=[
                    types.Part.from_text(
                        text=f"{PROGRESSION_ROADMAP_SYSTEM_PROMPT}\n\n{payload_json}"
                    )
                ],
            )
        ],
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=ProgressionRoadmap,
            thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.MINIMAL),
            temperature=0.2,
            max_output_tokens=1200,
        ),
    )
    raw = (response.text or "").strip()
    if not raw:
        raise RuntimeError("Empty response from Gemini Progression Roadmap generator.")
    return reconcile_progression_roadmap(ProgressionRoadmap.model_validate_json(raw))
