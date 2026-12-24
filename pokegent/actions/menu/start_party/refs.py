"""Stable scene and registry references for START and field-party menus."""

START = "menu.start"
PARTY_LIST = "party.list"
PARTY_ACTION = "party.action"
PARTY_REORDER = "party.reorder"
PARTY_HELD_ITEM = "party.held_item"

#: phases in which the party screen asks something beside its lists
QUESTIONS = ("choose_move", "yes_no")
ASKING = (*QUESTIONS, "ack_message")

CLAIMED_SCENES = frozenset({START, PARTY_LIST, PARTY_ACTION, PARTY_REORDER, PARTY_HELD_ITEM})

REF_SELECT = "start_party.select"
#: Give owns the bag -> party return transit, so it needs its own busy policy.
REF_GIVE = "start_party.give"
#: The answer to a question the open party screen asks: which move, or yes/no.
REF_ANSWER = "start_party.answer"
POST_EXPECTED = "start_party.expected"
POST_MOVED_ON = "start_party.moved_on"
