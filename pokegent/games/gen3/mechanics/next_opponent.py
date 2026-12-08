"""Progression facts for the next badge, the first League challenge, or the post-Champion step."""
from functools import lru_cache
from typing import Any

from pokegent.games.gen3.firered.rom import constants as C
from pokegent.games.gen3.mechanics.postgame import next_step_text
from pokegent.games.gen3.mechanics.team_planning import E4_TRAINERS

# include/constants/opponents.h at constants.PRET_COMMIT; ordered by badge,
# not trainer id (Sabrina precedes Blaine; Giovanni also has non-gym rows).
GYM_TRAINERS = (
    ("Brock", 414), ("Misty", 415), ("Lt. Surge", 416), ("Erika", 417),
    ("Koga", 418), ("Sabrina", 420), ("Blaine", 419), ("Giovanni", 350),
)
E4_FLAGS = (
    C.FLAG_DEFEATED_LORELEI, C.FLAG_DEFEATED_BRUNO,
    C.FLAG_DEFEATED_AGATHA, C.FLAG_DEFEATED_LANCE,
)


@lru_cache(maxsize=1)
def _trainer_table_from_rom(path: str) -> Any:
    """Use the same supported-ROM admission as start_party.facts."""
    if not path:
        return None
    from pokegent.games.gen3.firered.rom.rom_data import (
        identify_rom_file,
        load_profiles,
        require_supported,
    )
    from pokegent.games.gen3.firered.rom.trainer import TrainerTable

    profiles = load_profiles()
    profile = require_supported(identify_rom_file(path, profiles), profiles)
    with open(path, "rb") as handle:
        return TrainerTable(handle.read(), profile)


def next_opponent(snapshot: Any, trainer_table: Any, tables: Any) -> dict[str, Any]:
    """Resolve facts only; unreadable progression or party data stays unknown.

    Champion variants require a verified saved-starter/script binding, which
    this resolver does not have. No objective labels or trainer-name matching.
    """
    try:
        badges = set(snapshot.player.badges)
        if not badges <= set(range(1, C.NUM_BADGES + 1)):
            return {"unknown": "invalid badges"}
        missing = next((i for i in range(1, C.NUM_BADGES + 1) if i not in badges), None)
        if missing is not None:
            name, trainer_id = GYM_TRAINERS[missing - 1]
        else:
            if snapshot.flags.is_set(C.FLAG_LEAGUE_REMATCH):
                return {"unknown": "League rematch roster unverified"}
            if snapshot.flags.is_set(C.FLAG_SYS_GAME_CLEAR):
                # The Hall of Fame clears the defeat flags, so they no longer mean "next is
                # Lorelei". The post-Champion quest is pending (mechanics.postgame); the step is
                # advisory, not a claim the League entrance is physically closed.
                result = {"none": "no next opponent while the post-Champion quest is pending",
                          "source": "flags"}
                step = next_step_text(snapshot)
                return {**result, "next_step": step} if step else result
            unbeaten = next((i for i, flag in enumerate(E4_FLAGS)
                             if not snapshot.flags.is_set(flag)), None)
            if unbeaten is None:
                if snapshot.flags.is_set(C.FLAG_DEFEATED_CHAMP):
                    return {"unknown": "all League opponents defeated"}
                return {"unknown": "Champion variant unverified"}
            name, trainer_id = tuple(E4_TRAINERS.items())[unbeaten]
        if trainer_table is None:
            return {"unknown": "ROM unavailable"}
        members = trainer_table.party(trainer_id).members[:6]
        if not members:
            return {"unknown": "opponent party unavailable"}
        party = [[tables.species_name(m.species), m.level,
                  "/".join(tables.type_name(t) for t in
                           dict.fromkeys(tables.species(m.species).types))] for m in members]
        return {"name": name, "trainer_id": trainer_id, "source": "flags",
                "confidence": "verified", "party": party}
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, OSError, RuntimeError):
        return {"unknown": "opponent data unreadable"}
