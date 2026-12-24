# Optional addon: System One

`addons/system_one` is the optional decision provider; its hybrid decider lives in
`addons/system_one/hybrid.py`. It chooses among the field planner's precomputed options. Core play
does not need it: the field frame always carries core controls, and `field.planner: false` with
`decider: agent` runs without planner options
([configuration](configuration.md#core-field-controls-and-the-planner-switch)).

The dashboard and the picture and sound stream were removed. Stream, Discord, Twitch and voice are
not part of pokegent. Another program can watch a run through the read-only interface in
[contracts, section 15](contracts.md#15-watching-a-run-read-only).
