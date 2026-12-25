# Runtime invariants

What we are building and what counts as a fix: [the working agreement](docs/working-agreement.md).

Pokegent reads RAM and locally supplied ROM facts, offers typed actions, and verifies results.
One emulator has one writer. Unknown legality pauses execution. Unknown scenes also pause, except
the hybrid window of conservative agent primitives (on by default, opt-out; docs/contracts.md,
rule 8). Revalidate before input and verify each action against current RAM. Never release a
Pokémon, discard HMs or key items, deposit the last healthy Pokémon, or confirm an irreversible
prompt without explicit intent
in the current objective. The open mode (`field.open`, set by `pokegent play`) gives the agent
what a person with the pad has: the buttons on every settled screen and YES to an irreversible
prompt, as a typed option marked `irreversible`. There, choosing that option is the explicit intent;
a blind A is withheld while such a prompt may be open. Optional providers may fail open; action legality must fail closed.

Game inputs and locally generated data belong outside this checkout. See docs/local-data.md.
