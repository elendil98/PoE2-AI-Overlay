"""Unit tests for Phase 2: stat extraction, PoB2 importer, and live GearManager."""

import base64
import zlib

from poe2_overlay.core.item_parser import parse_poe2_item
from poe2_overlay.core.stat_extractor import extract_item_stats, map_item_class_to_slot
from poe2_overlay.sync.gear_manager import GearManager
from poe2_overlay.sync.pob_importer import decode_pob_code, import_from_pob_input
from poe2_overlay.sync.profile_builder import create_sample_stormlord_import


def test_stat_extractor_and_slot_mapping():
    raw_ring = """Item Class: Rings
Rarity: Rare
Storm Band
Topaz Ring
--------
Item Level: 80
--------
+24% to Lightning Resistance (implicit)
--------
+72 to maximum Life
+14% to all Elemental Resistances
+28% to Chaos Resistance
+20 to Strength and Dexterity
+15 to all Attributes
"""
    item = parse_poe2_item(raw_ring)
    assert item is not None
    assert map_item_class_to_slot(item.item_class) == "Ring 1"

    stats = extract_item_stats(item)
    assert stats.max_life == 72
    assert stats.fire_res == 14
    assert stats.cold_res == 14
    assert stats.lightning_res == 38  # 24 implicit + 14 all ele
    assert stats.chaos_res == 28
    assert stats.str_bonus == 35  # 20 dual + 15 all
    assert stats.dex_bonus == 35
    assert stats.int_bonus == 15


def test_pob2_code_decode_and_import():
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<PathOfBuilding>
  <Build className="Duelist" ascendClassName="Master at Arms" level="84">
    <PlayerStat stat="FireResist" value="75"/>
    <PlayerStat stat="ColdResist" value="63"/>
    <PlayerStat stat="LightningResist" value="75"/>
    <PlayerStat stat="ChaosResist" value="20"/>
    <PlayerStat stat="Str" value="190"/>
    <PlayerStat stat="Dex" value="145"/>
    <PlayerStat stat="Int" value="78"/>
    <PlayerStat stat="ReqStr" value="168"/>
    <PlayerStat stat="ReqDex" value="140"/>
    <PlayerStat stat="ReqInt" value="72"/>
  </Build>
  <Skills>
    <Skill enabled="true">
      <Gem nameSpec="Tempest Flurry" enabled="true"/>
      <Gem nameSpec="Herald of Thunder" enabled="true"/>
    </Skill>
  </Skills>
  <Tree activeSpec="1">
    <Spec treeVersion="0_1" nodes="101,204,309,412,518,622"/>
  </Tree>
  <Items activeItemSet="1">
    <Item id="1">
Rarity: RARE
Iron Coil
Sapphire Ring
Item Level: 76
Implicits: 1
+25% to Cold Resistance
+65 to maximum Life
+22% to Fire Resistance
+18 to Dexterity
    </Item>
    <Item id="2">
Rarity: RARE
Storm Edge
Iron Greatsword
Physical Damage: 40-80
Attacks per Second: 1.40
Item Level: 25
Implicits: 0
+25% increased Physical Damage
    </Item>
    <ItemSet id="1">
      <Slot name="Ring 1" itemId="1"/>
      <Slot name="Weapon 1 Swap" itemId="2"/>
    </ItemSet>
  </Items>
</PathOfBuilding>
"""
    compressed = zlib.compress(xml.encode("utf-8"))
    code = base64.urlsafe_b64encode(compressed).decode("ascii").rstrip("=")

    decoded_xml = decode_pob_code(code)
    assert "<PathOfBuilding>" in decoded_xml

    res = import_from_pob_input(code)
    assert res.character.char_class == "Duelist"
    assert res.character.ascendancy == "Master at Arms"
    assert res.character.level == 84
    assert "Tempest Flurry" in res.character.skills
    assert res.sheet_res["cold"] == 63
    assert res.attr_reqs["dex"] == 140
    assert "Ring 1" in res.equipped_items
    ring = res.equipped_items["Ring 1"]
    assert ring.name == "Iron Coil"
    assert len(ring.implicit_mods) == 1
    assert len(ring.explicit_mods) == 3

    assert "Weapon 1" in res.equipped_items
    wpn = res.equipped_items["Weapon 1"]
    assert wpn.item_class == "Two Hand Swords"
    assert wpn.weapon is not None
    assert wpn.weapon.pdps == 84.0

    assert res.character.passive_tree.node_count == 6
    assert res.character.passive_tree.tree_version == "0_1"
    assert len(res.character.passive_tree.tree_hash) == 8


def test_gear_manager_live_equip_updates_res_and_attr_margins(tmp_path):
    gm = GearManager(
        gear_path=tmp_path / "equipped_gear.json",
        profile_path=tmp_path / "build_profile.json",
    )
    sample = create_sample_stormlord_import()
    profile = gm.import_build(sample)

    assert profile.res_totals["cold"] == 62
    assert profile.res_gaps["cold"] == -13
    assert profile.attr_margins["int"] == 4  # 76 - 72
    old_hash = profile.profile_hash

    # Equip a much stronger ring into the weaker ring slot (Ring 2 had +18% Cold Res, +12 Int)
    upgrade_ring_raw = """Item Class: Rings
Rarity: Rare
Frost Ward
Sapphire Ring
--------
Item Level: 82
--------
+28% to Cold Resistance (implicit)
--------
+82 to maximum Life
+20% to Cold Resistance
+25% to Chaos Resistance
+16 to Intelligence
"""
    ring_item = parse_poe2_item(upgrade_ring_raw)
    assert ring_item is not None

    equipped_slot, updated = gm.equip_item(ring_item)
    assert equipped_slot == "Ring 2"
    # Cold res increased by (48 - 18) = +30 -> 62 + 30 = 92% (capped, gap == 0!)
    assert updated.res_totals["cold"] == 92
    assert updated.res_gaps["cold"] == 0
    # Int increased by (16 - 12) = +4 -> margin 4 + 4 = +8
    assert updated.attr_margins["int"] == 8
    assert updated.profile_hash != old_hash
    assert (tmp_path / "equipped_gear.json").exists()
    assert (tmp_path / "build_profile.json").exists()


def test_charm_no_duplicate_and_3slot_comparison(tmp_path):
    from poe2_overlay.core.local_rules import evaluate_locally

    gm = GearManager(
        gear_path=tmp_path / "equipped_gear.json",
        profile_path=tmp_path / "build_profile.json",
    )
    gm.import_build(create_sample_stormlord_import())

    c1 = parse_poe2_item(
        "Item Class: Charms\nRarity: Unique\nBreath of the Mountains\nSapphire Charm\n--------\nItem Level: 6\n--------\n+25% to Cold Resistance"
    )
    c2 = parse_poe2_item(
        "Item Class: Charms\nRarity: Magic\nStone Charm\n--------\nItem Level: 12\n--------\n10% increased Duration"
    )
    c3 = parse_poe2_item(
        "Item Class: Charms\nRarity: Magic\nStaunching Charm\n--------\nItem Level: 38\n--------\n+18% to Fire Resistance"
    )
    assert c1 and c2 and c3

    s1, _ = gm.equip_item(c1)
    assert s1 == "Charm 1"
    # Spamming F6 on the exact same charm must NOT duplicate it into Charm 2!
    s1_again, _ = gm.equip_item(c1)
    assert s1_again == "Charm 1"
    assert "Charm 2" not in gm.gear.slots

    # Fill Charm 2 (weakest) and Charm 3
    assert gm.equip_item(c2, slot_override="Charm 2")[0] == "Charm 2"
    assert gm.equip_item(c3, slot_override="Charm 3")[0] == "Charm 3"

    # A new strong charm must compare against all 3 and target Charm 2 (the weakest!)
    new_charm = parse_poe2_item(
        "Item Class: Charms\nRarity: Magic\nTopaz Charm of Warding\n--------\nItem Level: 75\n--------\n+30% to Lightning Resistance\n+20% to Chaos Resistance"
    )
    assert new_charm is not None
    dec = evaluate_locally(new_charm, gm.profile, gm.gear)
    assert dec.target_slot == "Charm 2"
    assert dec.result.comparison_badge is not None
    assert "Charm 2" in dec.result.comparison_badge


def test_pob2_import_filters_out_support_gems():
    mixed_xml = """<PathOfBuilding2>
      <Build level="60" className="Duelist" ascendClassName="Master at Arms"/>
      <Skills>
        <Skill mainActiveSkill="1" enabled="true">
          <Gem nameSpec="Conduit of the Stormy Seas" skillId="ConduitOfTheStormySeasPlayer" enabled="true"/>
          <Gem nameSpec="Shock and Awe" skillId="ShockAndAwePlayer" enabled="true"/>
          <Gem nameSpec="Blade Conduit" skillId="BladeConduitPlayer" enabled="true"/>
          <Gem nameSpec="Charged Slash" skillId="ChargedSlashPlayer" enabled="true"/>
          <Gem nameSpec="Combat Frenzy" skillId="CombatFrenzyPlayer" enabled="true"/>
          <Gem nameSpec="Defiance Banner" skillId="DefianceBannerPlayer" enabled="true"/>
          <Gem nameSpec="Bloodied Blade" skillId="BloodiedBladePlayer" enabled="true"/>
          <Gem nameSpec="War Banner" skillId="WarBannerPlayer" enabled="true"/>
          <Gem nameSpec="Worldcutter" skillId="WorldcutterPlayer" enabled="true"/>
          <Gem nameSpec="Lightning Attunement" skillId="SupportLightningAttunementPlayer" support="true" enabled="true"/>
          <Gem nameSpec="Living Lightning I" skillId="LivingLightningPlayer" enabled="true"/>
          <Gem nameSpec="Cooldown Recovery II" skillId="SupportCooldownRecoveryPlayerTwo" enabled="true"/>
          <Gem nameSpec="Prolonged Duration II" gemId="Metadata/Items/Gems/SupportGemProlongedDuration" enabled="true"/>
          <Gem nameSpec="Encroaching Ground" enabled="true"/>
          <Gem nameSpec="Ancestral Call I" enabled="true"/>
          <Gem nameSpec="Lunar Bombardment" enabled="true"/>
          <Gem nameSpec="Charge Profusion I" enabled="true"/>
          <Gem nameSpec="Refraction II" skillId="SupportRefractionPlayerTwo" enabled="true"/>
          <Gem nameSpec="Defensive Stance" enabled="true"/>
          <Gem nameSpec="Rapid Attacks II" enabled="true"/>
          <Gem nameSpec="Mystery Gem" support="true" enabled="true"/>
        </Skill>
      </Skills>
      <Tree><Spec treeVersion="0_1" nodes="28492"/></Tree>
      <Items/>
    </PathOfBuilding2>"""
    code = base64.urlsafe_b64encode(zlib.compress(mixed_xml.encode("utf-8"))).decode("ascii")
    res = import_from_pob_input(code)
    assert res.character.skills == [
        "Conduit of the Stormy Seas",
        "Shock and Awe",
        "Blade Conduit",
        "Charged Slash",
        "Combat Frenzy",
        "Defiance Banner",
        "Bloodied Blade",
        "War Banner",
        "Worldcutter",
    ]
