"""Weapon DPS calculations for Path of Exile 2 items."""

from __future__ import annotations

from poe2_overlay.core.models import WeaponStats


def compute_weapon_dps(weapon: WeaponStats, generic_ele_avg: float = 0.0) -> WeaponStats:
    """Populate pDPS, eDPS (and per-element DPS), chaos DPS, and total DPS in-place."""
    aps = weapon.attacks_per_second or 0.0
    if aps <= 0.0:
        return weapon

    if weapon.physical:
        weapon.pdps = round(weapon.physical.average * aps, 1)

    if weapon.fire:
        weapon.fire_dps = round(weapon.fire.average * aps, 1)
    if weapon.cold:
        weapon.cold_dps = round(weapon.cold.average * aps, 1)
    if weapon.lightning:
        weapon.lightning_dps = round(weapon.lightning.average * aps, 1)
    if weapon.chaos:
        weapon.chaos_dps = round(weapon.chaos.average * aps, 1)

    typed_edps = weapon.fire_dps + weapon.cold_dps + weapon.lightning_dps
    if typed_edps > 0.0:
        weapon.edps = round(typed_edps, 1)
    elif generic_ele_avg > 0.0:
        weapon.edps = round(generic_ele_avg * aps, 1)

    weapon.total_dps = round(weapon.pdps + weapon.edps + weapon.chaos_dps, 1)
    return weapon
