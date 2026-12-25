# Pokegent roadmap

One line: `main`. After #899 there is no `next`, no `live`, no integration branch, no backports — every change is a PR to `main` and live moves to a merged commit.

## Direction

- The screen decides what is possible: every reachable tile, person, item, menu row and button is a choice.
- The goal and the route only mark the way — they never remove a choice, and no goal is refused because the planner has no route yet.
- Facts come from RAM and the ROM; every action is checked before input and verified after.
- A gap never stops a run; with no typed option the agent gets the screen and the buttons.

## Work packages (proposal, not a delivery gate)

| WP | Priority | Deliverable | Acceptance / dependency |
|----|----------|-------------|-------------------------|
| R01 | P0 | Pinned architecture baseline, capability map, registry, gaps | Docs delivered; detailed import/test/assertion inventory separate |
| R02 | P0 | PokéBot Gen3 source audit | Source commit pinned; mechanics mapped to capability IDs; missing cases/tests |
| R03 | P0 | Jev/System One research | Legal-choice payloads, battle facts, recovery, end-to-end claims, benchmarks |
| R04 | P0 | Nous upstream divergence | Reusable MIT code traced; local API/actor/session differences; provenance pins |
| R05 | P1 | Decompilation/game profile research | Symbol/data extraction, ROM identity/revision; no game datasets shipped |
| R06 | P1 | Showdown, damage-calc, PKHeX research | Version-aware battle/data contracts; differential tests; license review |
| R07 | P1 | Knowledge layer | Local-first versioned knowledge; optional external API/MCP; no remote dependence |
| R08 | P1 | DS automation research | Archived PokéBot NDS, DS emulators, Gen 4/5 state/controls compared; no premature backend |
| R09 | P0 | Reproducible evaluation | Public synthetic corpus, private native scenario manifest, campaign outcomes for all modes |
| R10 | P1 | Game plugin and backend contracts | FireRed characterized; minimum seam on second title and alternate backend proven; gates |
| R11 | P2 | Add-on extension research | Policies use public core capabilities; shiny, Nuzlocke, speedrun, RNG |
| R12 | P0/P1 | OSS maintenance | Reproducibility, security, contribution ownership, release/compatibility evidence |

## Delivery and release policy

- Small independent changes on disjoint files; each PR has one maintainer review and green exact-head CI before merge.
- Maintainers own merging; the gameplay/stream agent may open/update PRs but never merges.
- Release candidates are batched and need one operator canary approval.
- Release, compatibility and title-support claims are evidence-gated. No calendar date, reliability target, or support promise for other titles.
- Report support per exact game, region/revision, backend and host — boot, readable state, basic actions, complete story, ordinary postgame mechanics, and repeated reproducible autonomous play are distinct levels.

See docs/working-agreement.md, docs/research/registry.yaml, docs/capabilities/taxonomy.yaml, and existing issues.
