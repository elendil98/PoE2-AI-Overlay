"""Unit tests for Phase 5: Multi-Character Profiles and slot clearing."""

import pytest

from poe2_overlay.core.item_parser import parse_poe2_item
from poe2_overlay.sync.gear_manager import GearManager


def test_multi_character_profiles_isolation_and_delete(tmp_path):
    profiles_dir = tmp_path / "profiles"
    gm = GearManager(profiles_dir=profiles_dir, active_profile="TestHero")

    sword = parse_poe2_item(
        "Item Class: Two Hand Swords\nRarity: Rare\nLoath Needle\nFlourished Longsword\n--------\nPhysical Damage: 100-140\nAttacks per Second: 1.20\n--------\nItem Level: 35\n--------\n90% increased Physical Damage"
    )
    assert sword is not None
    gm.equip_item(sword)
    assert "Weapon 1" in gm.gear.slots

    # Create a second character profile ("Stormweaver") -> starts clean
    gm.create_profile("Stormweaver")
    assert gm.active_profile == "Stormweaver"
    assert len(gm.gear.slots) == 0
    assert set(gm.list_profiles()) == {"TestHero", "Stormweaver"}

    # Equip a wand on Stormweaver
    wand = parse_poe2_item(
        "Item Class: Wands\nRarity: Rare\nSpark Branch\nWithered Wand\n--------\nItem Level: 40\n--------\n+2 to Level of all Lightning Skills"
    )
    assert wand is not None
    gm.equip_item(wand)
    assert gm.gear.slots["Weapon 1"].item.name == "Spark Branch"

    # Switch back to TestHero -> original sword is untouched!
    gm.switch_profile("TestHero")
    assert gm.gear.slots["Weapon 1"].item.name == "Loath Needle"

    # Renaming to an existing profile name (case-insensitive) must raise FileExistsError
    with pytest.raises(FileExistsError):
        gm.rename_profile("TestHero", "stormweaver")

    # Valid rename preserves gear and updates active_profile
    renamed = gm.rename_profile("TestHero", "TestHero_Duelist")
    assert renamed == "TestHero_Duelist"
    assert gm.active_profile == "TestHero_Duelist"
    assert gm.gear.slots["Weapon 1"].item.name == "Loath Needle"
    assert set(gm.list_profiles()) == {"TestHero_Duelist", "Stormweaver"}

    # Clear Weapon 1 slot
    gm.clear_slot("Weapon 1")
    assert "Weapon 1" not in gm.gear.slots

    # Delete Stormweaver profile -> TestHero_Duelist remains
    remaining = gm.delete_profile("Stormweaver")
    assert remaining == "TestHero_Duelist"
    assert gm.list_profiles() == ["TestHero_Duelist"]

    # Refuses to delete the last remaining profile
    with pytest.raises(ValueError):
        gm.delete_profile("TestHero_Duelist")


def test_profile_poeninja_url_persistence(tmp_path) -> None:
    from poe2_overlay.core.models import BuildProfile

    profiles_dir = tmp_path / "profiles"
    gm = GearManager(profiles_dir=profiles_dir, active_profile="TestHero")
    default_profile = BuildProfile()
    assert default_profile.poeninja_url == ""

    url = "https://poe.ninja/poe2/profile/TestAccount-0001/standard/character/TestHero"
    default_profile.poeninja_url = url
    gm.profile = default_profile
    gm.save()

    reloaded = GearManager(profiles_dir=profiles_dir, active_profile="TestHero")
    assert reloaded.profile is not None
    assert reloaded.profile.poeninja_url == url
