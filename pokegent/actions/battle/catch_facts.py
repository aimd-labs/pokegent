"""What a catch of the active wild Pokemon would mean for the Pokedex and the objective."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from pokegent.actions.battle.view import BattleView

_SPECIES_RE = re.compile(r"(?:dex_owned|species)[^0-9]{0,24}(\d+)", re.I)


def wanted_species(objective: Any) -> int | None:
    """Read the dex-owned species from either the future structured objective or its summary."""
    if isinstance(objective, Mapping):
        probes = objective.get("success_probes", ())
        leaves = (
            child
            for probe in probes if isinstance(probe, Mapping)
            for child in (probe.get("children", ()) if probe.get("kind") == "any_of" else (probe,))
        )
        for probe in leaves:
            if isinstance(probe, Mapping) and probe.get("kind") == "dex_owned":
                value = probe.get("species")
                if isinstance(value, int) and value > 0:
                    return value
    if isinstance(objective, str):
        try:
            value = json.loads(objective)
        except (TypeError, ValueError):
            value = None
        if isinstance(value, Mapping):
            found = wanted_species(value)
            if found is not None:
                return found
        match = _SPECIES_RE.search(objective)
        if match:
            return int(match.group(1))
    return None


def snapshot_owned_species(snapshot: Any) -> frozenset[int] | None:
    """Return the owned national-dex numbers parsed by the FireRed snapshot reader."""
    pokedex = getattr(snapshot, "pokedex", None)
    value = getattr(pokedex, "owned", None) if pokedex is not None else None
    if value is None:
        return None
    try:
        return frozenset(int(x) for x in value if int(x) > 0)
    except (TypeError, ValueError):
        return None


def foe_facts(view: BattleView, snapshot: Any, objective: Any) -> dict[str, Any]:
    foe = view.opponent
    wanted = wanted_species(objective)
    owned = snapshot_owned_species(snapshot)
    dex = view.tables.national_dex(foe.species) if view.tables is not None else None
    new = None if owned is None or dex is None else dex not in owned
    state = (
        "wanted"
        if dex is not None and wanted == dex
        else "unknown"
        if new is None
        else "new to the Pokedex"
        if new
        else "already owned"
    )
    facts: dict[str, Any] = {
        "wild_target": f"{foe.name} ({state})",
        "wanted_species": wanted,
        "foe_new_to_pokedex": new,
    }
    if dex is not None and wanted == dex:
        facts["wanted"] = True
        facts["wanted_text"] = "WANTED: this is the Pokemon the objective needs"
    elif wanted is not None:
        facts["wanted"] = None if dex is None else False
    return facts
