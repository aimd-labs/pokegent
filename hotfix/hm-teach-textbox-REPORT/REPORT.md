# HM teach: read the answer window only when it exists

## Symptom
An HM taught to a party member with a full moveset opens a text box ("<MON> wants to learn
<MOVE>.") before the YES/NO window is allocated. `teach_hm` read the answer state straight off
`obs.snapshot.ui.menu`, so the frame that `_teach_prompt_observation` (the #693 fix) now admits
raised `AttributeError: 'NoneType' object has no attribute 'yes_no'` instead of pressing A. The
run then died inside the macro rather than advancing the prompt; the TM path was unaffected because
`decode_replacement_prompt` re-checks `ui.menu`.

## Fix
`pokegent/actions/field/macros.py` (`teach_hm`, the four-move branch): take `menu` once and treat
an unallocated menu as "no answer window yet", so the loop falls through to the A tap. No other
branch changed; when the window does exist the decision is identical to before.

## Evidence
- RED: `tests/test_teach_hm_text_only_prompt.py` on the unfixed tree —
  `AttributeError: 'NoneType' object has no attribute 'yes_no'` at `macros.py:1945`.
- GREEN: same test, 1 passed in 0.52 s; the driven macro yields the TM Case presses, waits on a
  text-only frame, and its next step is the A tap (3 taps total, no `RuntimeError` from the
  20-iteration guard).
- Neighbours: 347 passed (every test touching macros / teach / prompt) in 29.31 s.
- `ruff check` clean on both files.

## Scope
Test-only scaffolding drives the real generator with authored frames; `_open_tm_case`,
`_move_cursor` and `_select_party_slot` are stubbed so only the prompt loop runs. Nothing in the
test is native capture data.
