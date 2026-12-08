# Setup doctor (static prerequisite report)

After installing the Pokegent Python package in the intended environment, use the console
script to inspect first-run prerequisites without launching or installing anything:

```sh
pokegent doctor --rom /absolute/private/own-game.gba
```

Omit `--rom` to see that an explicit path is still required. The command does not search for
ROMs or use an inherited `FIRERED_ROM_PATH`. The current first-run scope is the documented
Ubuntu 24.04 amd64, CPython 3.11, mGBA binding 0.10.2 and shipped supported FireRed profile.
Other titles/platforms remain unqualified. An operator-provided profile override is not covered.

The JSON schema `setup-doctor/1` has an overall status and named checks with a
`pass`, `blocked` or `pending` status and a stable reason code:

- Host and interpreter: matches the documented environment, not full host provisioning.
- mGBA metadata: matches the documented installed distribution version, **not** an import/ABI test.
- ROM: explicit local regular file, bounded read (at most 32 MiB plus one byte), exact shipped
  identity via the existing profile validator. No extension-based support claim. The check is
  point-in-time and assumes user-controlled paths; runtime admission still must verify inputs.
- Native ABI, local data, runtime and gameplay remain pending. A static pass cannot prove them.

The installed console script and `python -m pokegent.cli doctor` both exit 0 for
`static_preflight_passed` and 2 for `blocked`.
No ROM, save, generated local data, config or installation changes are performed; no provider,
emulator, subprocess or network calls are made by the doctor. Ordinary Python imports may
produce interpreter caches. The report omits private paths, measured ROM hashes and exception
details. Review local diagnostic output before sharing.

Next actions are the existing [native preflight](native-install.md),
[local data setup](../local-data.md#explicit-local-setup),
[agent connection](connect-your-agent.md) and [clean-start verification](clean-start.md).
Do not bypass a blocked check or claim gameplay readiness. Full bootstrap, native diagnostics,
cache checks and fresh-agent acceptance remain separate work under
[#555](https://github.com/aimd-labs/pokegent/issues/555).
