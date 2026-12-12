"""Verified FireRed event predicates for objective event claims (#674).

An objective cannot turn an arbitrary flag, var, badge or trainer bit into a story event by naming
it. Recognised event ids are listed here with the persistent saved-state facts that the game's
verified constants say record them. A proof supplied in an objective must be one of those facts;
unknown event ids and unrelated proofs are rejected by validation. This is deliberately a small
adapter contract: adding an event requires a verified mapping here, not a caller-supplied one.
"""

from __future__ import annotations

from pokegent.games.gen3.firered.rom import constants as C
from pokegent.goals.models import BadgeProbe, EventProof, FlagProbe, GameClear, VarAtLeastProbe

#: event id -> saved-state facts that prove it. The ids are objective ids; the facts use the
#: verified flag and badge constants in ``rom/constants.py``.
_EVENTS: dict[str, tuple[EventProof, ...]] = {
    "game_clear": (GameClear(), FlagProbe(flag=C.FLAG_SYS_GAME_CLEAR)),
    "defeat_lorelei": (FlagProbe(flag=C.FLAG_DEFEATED_LORELEI),),
    "defeat_bruno": (FlagProbe(flag=C.FLAG_DEFEATED_BRUNO),),
    "defeat_agatha": (FlagProbe(flag=C.FLAG_DEFEATED_AGATHA),),
    "defeat_lance": (FlagProbe(flag=C.FLAG_DEFEATED_LANCE),),
    "defeat_champion": (FlagProbe(flag=C.FLAG_DEFEATED_CHAMP),),
    "earn_badge_1": (BadgeProbe(badge=1),),
    "earn_badge_2": (BadgeProbe(badge=2),),
    "earn_badge_3": (BadgeProbe(badge=3),),
    "earn_badge_4": (BadgeProbe(badge=4),),
    "earn_badge_5": (BadgeProbe(badge=5),),
    "earn_badge_6": (BadgeProbe(badge=6),),
    "earn_badge_7": (BadgeProbe(badge=7),),
    "earn_badge_8": (BadgeProbe(badge=8),),
    "recover_sapphire": (FlagProbe(flag=C.FLAG_RECOVERED_SAPPHIRE),),
    "get_ruby": (FlagProbe(flag=C.FLAG_GOT_RUBY),),
    "restore_network_machine": (FlagProbe(flag=C.FLAG_SYS_CAN_LINK_WITH_RS),),
    # The Lorelei/Rockets scene in the back of Icefall Cave. Its script sets the scientist-hide
    # flag and raises the scene var to 1 together after the interaction; neither is reset.
    "four_icefall_clear": (
        VarAtLeastProbe(var=C.VAR_MAP_SCENE_ICEFALL_CAVE_BACK, value=1),
        FlagProbe(flag=C.FLAG_HIDE_RUIN_VALLEY_SCIENTIST),
    ),
}
# ``national_dex`` is deliberately absent: the native predicate (IsNationalPokedexEnabled) needs
# the SaveBlock2 magic, VAR_NATIONAL_DEX == 0x6258 and the system flag together, and the magic
# is not read, so no single saved-state fact proves it.


def resolve_event(event: str) -> tuple[EventProof, ...] | None:
    """The verified predicates for a recognised event, or ``None`` (never a caller default)."""
    return _EVENTS.get(event)
