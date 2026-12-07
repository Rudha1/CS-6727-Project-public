# Environment notes

## Python

`python3` on this machine is **3.9.6** (the macOS system Python). The project
requires 3.11+, so the Makefile pins `PY311 = /opt/homebrew/bin/python3.11`
explicitly. Never invoke pipeline modules with a bare `python3`.

```bash
make install   # creates .venv and .venv-mitm from python3.11 and installs both
make lock      # freezes to requirements-lock.txt and requirements-mitm-lock.txt
```

The lock files are the reproducible record. `requirements.txt` and
`requirements-mitm.txt` carry the intent: lower bounds, plus why each
dependency is there.

## mitmproxy lives in its own venv

Until 2026-10-20 mitmproxy shared `.venv`. Adding the `anthropic` SDK for
screening broke that: mitmproxy 11.0.2 — the last release supporting Python
3.11 — pins `h11<=0.14`, and the SDK's HTTP stack requires `h11>=0.16`. No
version of either satisfies both.

So mitmproxy now lives in `.venv-mitm`, installed from `requirements-mitm.txt`,
and `doctor`, `validate-capture` and `capture` all run
`.venv-mitm/bin/mitmdump`. This was planned for: `src/audit/mitm_addon.py`
imports only the standard library plus PyYAML (and the stdlib-only
`audit.classify` / `audit.detectors`), so it runs there unmodified. That
constraint is the reason the addon does not use pydantic models.

```bash
.venv-mitm/bin/mitmdump -s src/audit/mitm_addon.py --set app_id=APP-07 --set session_dir=captures/APP-07
```

## The Anthropic API key

Screening calls the Anthropic API with the key in `ANTHROPIC_API_KEY`. Copy
`.env.example` to `.env` (gitignored) and fill it in; the Makefile reads `.env`
and exports the key, and `make doctor` fails if it is missing. The key is never
written anywhere else.

## Why this isn't in iCloud Drive

Moved out of `~/Library/Mobile Documents/com~apple~CloudDocs/…` into
`~/dev/CS-6727-Project` on 2026-09-20, for three reasons:

1. **`.gitignore` doesn't stop iCloud.** `private/` holds the ID→app-name map
   and `captures/` holds request bodies. In iCloud Drive both sync to Apple's
   servers regardless of being excluded from git, which cuts straight against
   the pseudonymisation rule.
2. **Sync races `.git`.** iCloud rewriting pack files mid-operation is a known
   way to corrupt a repo.
3. **Eviction breaks virtualenvs.** "Optimize Mac Storage" can evict `.venv`
   contents and produce baffling import errors mid-session.

GitHub is the backup for everything that's supposed to be shared anyway.

## iOS test device setup

`make doctor` prints these with the real values filled in:

1. Set the device's Wi-Fi HTTP proxy to this machine's LAN IP and mitmproxy's
   port (detected LAN IP is printed by `doctor`).
2. Visit `http://mitm.it` on the device and install the iOS profile.
3. **Enable full trust:** Settings → General → About → Certificate Trust
   Settings → toggle on `mitmproxy`. Installing the profile alone is *not*
   sufficient; without this step every TLS flow fails and would be
   misrecorded as pinning.
4. Re-run `make doctor` to confirm the CA fingerprint matches.
