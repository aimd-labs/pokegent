# How we work on Pokegent

For everyone who changes, reviews or plays this repository: Coach, Player, independent reviewers
and people. If another document disagrees with this one about direction, branches or what counts
as a fix, this one wins.

## What we are building

An agent that plays and understands Pokémon like a person with the console in hand. Since #899:

- **The screen decides what is possible.** Everything a person could do now is a choice: every
  reachable tile, person, item, menu row and button.
- **The goal and the route only mark the way.** They never remove a choice, and no goal is refused
  because the route planner has no way to it yet.
- **Facts come from RAM and the ROM.** Every action is checked before the input and verified after.
- **A gap never stops a run.** If no typed option fits, the agent gets the screen and the buttons.

The core stays small. Dashboard, stream, Discord, Twitch and voice live outside this repository
and read the bridge and the run files ([contracts, section 15](contracts.md)).

## One line: `main`

| Branch | Purpose | Lifetime |
|---|---|---|
| `main` | The only product. The live game runs a commit of it. | permanent |
| `fix/<issue>-<slug>`, `feat/…`, `docs/…`, `chore/…` | One change, one PR to `main`. | days; GitHub deletes it after the merge |

There is no second long-lived branch: no `next`, no `live`, no integration branch, no backports.

- **Live is a commit, not a branch.** Before switching the live game, check that its commit is on
  `main`: `git fetch origin && git merge-base --is-ancestor <commit> origin/main`.
- **Urgent live bugs take the same way:** PR to `main`, green checks, live moves to that commit.
  If it gets worse, live goes back to the commit before and the change is reverted on `main`.
- **A closed PR takes its branch with it.** GitHub keeps the commits under the PR.
- **Reports, diffs and logs belong in the PR text**, not in the tree.

`next` is frozen: nothing new goes there. The live game left it on 25 December 2026; it goes as soon as the
rest of its tests is sorted (#917).

## Before you write a fix

1. **Reproduce it on current `main` in open play.** A report from an older version is a lead, not
   a bug. If it does not happen on `main`, say so with the commit and close it.
2. **Ask what a person would do on this screen.** If the agent could do that too, it is a strategy
   question for the Player, not a code change.
3. **Name the general rule that is wrong.** One rule in one place, not one more case for a map,
   an item or a species. A second fix in the same family means the rule is wrong: stop patching
   and open one issue about the rule.
4. **Do not take anything away.** Refusing a goal or hiding a choice is not a fix for a bad plan.
   A bad goal gets a hint and stays allowed. The agent may be wrong, like a person.
5. **The promises stay green.** `tests/test_open_play_rules.py` holds what open play must never lose. If your
   change turns it red, the change is wrong, not the test. Only Falk takes a promise out. Moving code from
   `next` or fixing something else is no reason to drop an `open` rule on the way.
6. **Never filter noise case by case.** If a check needs a second exception, turn it around and name what
   counts. Seven pull requests in 80 minutes for one comparison (#962 to #972) were one wrong rule.
7. **Deleting code is a good fix.** Say in the PR what the change replaces.

A PR answers in its text: which rule was wrong, on which `main` commit it was reproduced, and what
the change makes unnecessary. It includes a test that fails before and passes after.

## Who does what

| Role | Does | Does not |
|---|---|---|
| **Falk** | Decides direction and what the agent may know or do. | |
| **Coach** | Owns `main` and the live commit, keeps the list of work short, fixes rules, merges on green checks, its own pull requests included. | Work around a gap by refusing goals; keep a second line. |
| **Player** | Plays, decides its own goals and moves, reports what a person could do and it could not. | Wait for the planner; merge. |
| **Independent reviewer** | Finds errors in the change and names the smallest correction, before or after the merge. | Hold back a merge because a formal approval is missing; ask for parity with another branch, or for tests of cases nobody can reach. |

At most three issues are `status/in-progress` at a time. The order is: a run that cannot go on,
then something a person can do and the agent cannot, then speed, then comfort.

A change is accepted when the Player has done the thing in the live game on a commit of `main`
that contains it. Green checks alone do not close a gameplay issue.

**The measure is the game, not the number of fixes:** badges, the Elite Four, the credits. When the run could go
on, going on comes before the next improvement.
