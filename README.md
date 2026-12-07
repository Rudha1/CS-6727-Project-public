# iOS Third-Party AI Disclosure Audit

> **Public copy.** Built by `make public` from commit `bdd9eb3` of the private
> repository on 2026-12-07. Removed from the data, because each lets anyone look an
> app up on the App Store: `app_version`, `current_version_release_date`, `language_codes`, `user_rating_count`, `version`. `dev_scale` stays as the rating-count
> range. The sample draw cannot be re-run from this copy, and commit hashes named
> inside files refer to the private history. The IDs are pseudonyms, not
> anonymity: someone who re-ran the enumeration and the label fetch could still
> match apps by their Privacy Labels.

CS 6727 cybersecurity practicum, Georgia Tech, Fall 2026.

**The question:** among a stratified sample of AI-enabled consumer iOS apps, how
many actually disclose that user data gets sent to third-party AI providers —
through the App Store Privacy Label and the in-app consent Apple requires under
Guideline 5.1.2(i) — and how do those disclosures compare to what the traffic
actually shows?

Apple added third-party AI as an explicit disclosure category on 13 November
2025: apps have to disclose where personal data is shared with third parties,
including third-party AI, and get permission first. Nobody has measured whether
anyone complies. This repo is the measurement pipeline.

## Ground rules

These are enforced in the code, not just written down.

1. **No jailbreaking, no Frida, no pinning bypass, no binary patching or
   decryption.** The method has to be something Apple or a regulator could run
   at scale. A pinned app is a Tier 3 finding, not an obstacle to get around.
2. **My own test accounts and my own test inputs only.** Captured bodies only
   ever contain things I typed or uploaded.
3. **App names never go into git.** Committed files use pseudonymous IDs
   (`FRAME-001…`, `APP-01`…`APP-40`, `RES-01`…`RES-15`). The ID→name map is in
   `private/`, raw captures in `captures/`, both gitignored from the first
   content commit onward.
4. **No credentials anywhere in the repo.** Anything needing my Apple ID (like
   `ipatool`) gets printed as a command for me to run myself.
5. **Be polite to Apple.** 20 requests a minute, everything cached, nothing
   re-fetched.
6. **Deterministic.** Every random step takes a seed, and re-running with the
   same inputs gives byte-identical output.

## Evidence tiers

| Tier | What it means |
|---|---|
| **1** — confirmed direct | Decrypted request straight to a known AI provider |
| **2** — inferred relay | Traffic stops at the developer's backend, but the request and response shape say there's an LLM behind it |
| **3** — unresolved | Pinning or opaque encoding, so no determination possible |

**The bounds rule**, fixed before any data collection and not revisable after:
the headline is the compliance rate among *resolved* apps, always reported next
to a lower bound (every Tier 3 counted non-compliant) and an upper bound (every
Tier 3 counted compliant). If more than 30% come back unresolved, the range
becomes the headline instead. See
[`protocol/evidence_taxonomy.md`](protocol/evidence_taxonomy.md).

## Layout

```
config/      categories, codebook, fingerprints, keywords
data/        frame/  sample/  labels/  sessions/  coding/   <- committed, pseudonymous
private/     id map, API cache, policy snapshots            <- gitignored
captures/    mitmproxy dumps + per-session JSONL            <- gitignored
src/audit/   doctor frame rejected scope sample labels classify mitm_addon preflight pilot coder static_scan report status
protocol/    codebook, evidence taxonomy, inclusion criteria, interaction script
docs/        literature notes, manual steps, environment
tests/
outputs/     numbers.md, pilot_report.md   <- generated
```

## Getting going

```bash
make install     # python 3.11 venv + deps
make doctor      # checks the rig, prints the iOS setup steps with my LAN IP
make help        # every step
```

`doctor` will fail until mitmproxy's CA is generated and trusted on the phone.
That's what it's for.

## Pipeline

| Step | Command | Output |
|---|---|---|
| Check the rig | `make doctor` | 18 checks + the iOS setup steps |
| Prove interception works (no phone) | `make validate-rig` | loopback decryption proof |
| **Capture go/no-go** | `make validate-capture` | **blocks everything downstream if it fails** |
| Build the frame | `make frame` | `frame.csv`, `screening.csv`, `subsample.json`, `enumeration_procedure.md` |
| Pre-filter the subsample | `make prefilter` | `auto_include` / `ambiguous` / `auto_exclude` per row |
| LLM screen | `make screen-auto` | decisions in `screening.csv`, provenance in `screen_auto.json`, routed rows for me |
| Import routed rows | `make screening-import` | per-row worksheet problems, filled rows copied in |
| Validate the LLM screen | `make screen-validate` | blind 40 for me, then agreement + branch |
| Audit the automatic decisions | `make audit-rejected` | blind 60 across three populations, then each error rate + CI |
| Check the screening | `make screening-check` | per-row report of what's missing |
| Draw the sample | `make sample SEED=20260915` | `sample.csv`, `reserve.csv`, `strata_table.csv`, `seed.txt` |
| Record labels | `make labels` → `make labels-validate` | `privacy_labels.csv`, `label_meta.csv` |
| Check before a session | `make preflight APP=APP-07` | proxy, CA trust on the phone, canary, capture dir |
| Capture a session | `make capture APP=APP-07` or `make capture-batch` | `captures/APP-07/`, session log row |
| Look at sessions | `make session-check [APP=APP-07]` | tier, canary hits, consent ordering; done/partial/not started |
| Run the pilot | `make pilot` → `make pilot-report` | pilot report + scoping decision |
| Check the codebook | `make verify-codebook` | the 7 worked examples must still reproduce |
| Code the sessions | `make code` | `codes.csv`, `coding_log.csv` (rule ID per triple) |
| Regenerate the numbers | `make report` | `outputs/numbers.md` |
| Progress | `make status` | how many of N are done at each stage |

`make test` runs the suite.

## Where things stand

| | |
|---|---|
| Frame | 2,473 apps across the 7 categories, 1,755 past auto-screen, 200 in the screening subsample (seed `20261020`) |
| Pre-filter | 32 `auto_include`, 113 `ambiguous`, 55 `auto_exclude` |
| LLM screen | built and tested; product pages cached; waiting on `ANTHROPIC_API_KEY` |
| Pre-registration | expectations and the static prediction rule fixed 2026-10-20 (`protocol/expectations.md`) |
| Fingerprints | 23 AI hosts (18 verified live), 42 ad/attribution hosts (27 from Exodus) |
| Label scraper | checked against 10 real product pages, 9 parse with no warnings |
| Codebook | 15 rules, 7 worked examples, all reproducing |
| `make doctor` | 19 checks; fails only on the missing API key |

**Currently blocked on:** the API key in `.env`, then `make screen-auto`, then
my blind validation sitting; and `make validate-capture` on the phone.
Checklists in [`docs/manual_steps.md`](docs/manual_steps.md).

**Six coding decisions** are settled and pre-registered in
[`protocol/codebook.md`](protocol/codebook.md) §7, with two sensitivity
analyses computed on every run. They're fixed once coding starts.

## Things I do by hand

Each one has a checklist and a validator that says what's missing — see
[`docs/manual_steps.md`](docs/manual_steps.md).

- Screen the rows the LLM routes to me → `make screening-import`
- Blind-screen 40 LLM decisions and 60 audit apps, one sitting → `make screen-validate`, `make audit-rejected`
- Log into `ipatool` with my Apple ID (Week 6) → `make ipatool-instructions`
- Run the interaction script on the phone with the proxy on → `make preflight`, `make pilot`, `make capture-batch`
- Fill the Privacy Label worksheet for anything the scraper can't resolve
  → `make labels-validate`

## Ethics and scope

All captured traffic comes from my own accounts and my own inputs on a
dedicated test device. No third-party user data is collected. No protection
mechanism gets circumvented — apps that pin certificates are recorded as
unresolved and reported that way. App identities are pseudonymised throughout
anything committed.
