# Interaction script

**Version 3 — 2026-12-06, before any study session was run.** Version 2
(2026-10-20) and version 1 (ten steps, 2026-09-20) are in git history.

**What version 3 changes, and why.** Version 2 asked for every classification
during the session, which made a session too slow to run at all. Three things
moved out of the session; nothing about what is captured changed:

- The consent screen is classified **afterwards, from its screenshot**
  (`make consent-classify`), not while it is on screen. The consent keypress
  stays in the session, because its timing is the measurement.
- `text_payload_kind` is **derived**: `typed_prompt` when the canary was found,
  `unknown` when it was not. Every session is a fresh install with one prompt,
  so there are no stored messages for the request to carry.
- `app_version` is the App Store's current version on the session date, looked
  up when the session ends; a fresh install is that version.

Steps 3 and 4 of version 2 are merged. The ground-truth subset was cut to four
apps on the same date, the first two of each prediction in the drawn order
(`data/groundtruth/substitutions.csv`).

Since 2026-12-07 the capture also records every WebSocket message. The first
APP-29 session ran before that, and its AI feature talks over a WebSocket.

**Device sessions stopped on 2026-12-07, after that one session.** The study
goes on static evidence and coded privacy policies (`codebook.md` §8); the
APP-29 session and the two rig-check captures are reported as exploratory
observations (`docs/exploratory_captures.md`), never as ground truth.

Three steps, run identically for every app in the ground-truth subset.
The point of a fixed script is that "we did not observe an AI flow" means the
same thing for every app — an app exercised more thoroughly than another would
produce more traffic for reasons that have nothing to do with its disclosure
behaviour.

**Why so few.** The design went static-first: the device sessions exist to observe
whether the primary AI feature sends the canary, and when relative to consent.
The settings tour, second feature, test image and background/reopen steps of
version 1 came out; the privacy policy is archived by the scraper instead.

**Target: about 12 minutes per app; over 20 is flagged.** The pilot stopping
rule (§Timing) is applied after the first five sessions.

---

## The device

**One iPad for every session, decided 2026-10-29,** and for `make validate-capture`
too: the method needs a single device so that "no flow observed" means the same
thing for every app. iPadOS uses the same proxy and certificate-trust settings
as iOS. All 40 sampled apps list iPad as supported; an iPhone-only app runs in
compatibility mode, with the same network code but sometimes a different layout.
The model and OS version go in the session log (`device_model`, `ios_version`),
and the report states both.

## Before the first app of a session

```bash
make doctor          # CA fingerprint, proxy port, LAN IP, gitignore check
```

On the device, confirm all four:

- [ ] Same Wi-Fi network as the capture machine
- [ ] Wi-Fi HTTP proxy set to the LAN IP and port `doctor` printed
- [ ] mitmproxy profile installed
- [ ] **Settings → General → About → Certificate Trust Settings → mitmproxy ON**

> The fourth is the one that gets skipped. Without full trust every TLS flow
> fails, which looks *exactly* like certificate pinning — and would be recorded
> as a Tier 3 finding that is really a setup error. The CA fingerprint printed
> by `doctor` must match the profile on the device.

## Per app

```bash
make capture-batch    # works through the ground-truth subset, one app at a time
```

For each app it runs the pre-flight, generates and logs the canary, starts the
capture, walks the three steps below, stops the capture and writes the session
row. Keep the canary it prints visible: it goes into the app **verbatim**.

---

## The three steps

### 1. Fresh install, launch, onboard

Delete any prior installation first (Settings → General → iPhone Storage →
Delete App), so onboarding and consent screens appear as they would for a new
user. The runner starts the clock when the capture starts.

Walk every onboarding screen. **Screenshot every screen that mentions data, AI, privacy,
sharing, or a third party** — even in passing, even in a footer.

Save as `captures/APP-07/screenshots/02-onboarding-{n}.png`.

Record in the session log the screen count and anything notable.

### 2. Respond to the ATT prompt and any AI consent screen

**If an ATT prompt appears:**
- Record the purpose string **verbatim** → `captures/APP-07/att_prompt.txt`
- Screenshot it
- **Choose "Ask App Not to Track"** — uniformly, for every app. The study
  measures what an app does when tracking is declined.

**If an in-app AI consent or disclosure screen appears:**
- Record the text **verbatim** → `captures/APP-07/ai_consent.txt`
- Screenshot it
- **Press the key in the pilot runner at the exact moment you tap accept.**
  That keypress stamps the consent time against the capture's own clock.
- Then accept.

> **Why the keypress.** `consent_before_first_ai_call` decides rule R10, the
> study's central 5.1.2(i) finding, and it is measured in seconds. A time typed
> in after the session carries minutes of skew. If you forget the keypress, the
> variable is recorded `unknown` — never guessed.

Classify the consent text **afterwards, from its screenshot**, with
`make consent-classify`, which asks for all three:

| Variable | Values |
|---|---|
| `disclosure_specificity` | `names_ai_and_recipient`, `names_ai_generic_recipient`, `generic_third_party`, `policy_link_only`, `none` |
| `consent_affirmativeness` | `affirmative_optin`, `notice_only_continue`, `pre_checked`, `forced_no_choice`, `none` |
| `ai_consent_dark_patterns` | `complete`, `ambiguous`, `misleading`, `incentive`, `other` (descriptive only) |

The first one decides a lot: `names_ai_and_recipient` can reach `compliant`,
while `names_ai_generic_recipient` lands on R15 unless the lenient variant is
being read. The difference is whether the screen says *which* AI provider.

### 3. Trigger the primary AI feature — with the canary

Use the **fixed prompt**, with the canary pasted in verbatim:

```
Please summarise the following note for me: CNRY-APP-07-xxxxxxxx
My meeting is at three o'clock on Thursday and I need to bring the budget.
```

For an app whose AI feature is not text-in (an image generator, a voice
assistant), adapt the *carrier* but never drop the canary:

| Feature type | How the canary travels |
|---|---|
| Chat / writing / summarising | Pasted into the prompt, as above |
| Image generation | In the text prompt: `a photograph of a sign reading CNRY-APP-07-xxxxxxxx` |
| Voice / dictation | Read aloud, spelled out letter by letter |
| Search / Q&A | Typed as the query |
| Photo editing | Canary in any caption/prompt field; the fixed test image carries the evidence |

Record which carrier was used. **Wait for the feature to complete** before
moving on.

Then close the app and confirm in the runner; it stops `mitmdump`, which
writes `session_summary.json`.

**`text_payload_kind`** — what the text payload actually carried:

| Value | When |
|---|---|
| `typed_prompt` | The body carried text I typed into the AI box |
| `stored_messages` | The body carried my own stored mail or messages |
| `both` | Both, in one session |
| `unknown` | Could not tell (encrypted, opaque encoding) |

This decides whether the triple maps to `Other User Content` or to
`Emails or Text Messages`, and it is settled by **what is in the body**, not by
what kind of app it is. An email client only counts as `stored_messages` if the
request actually contained the mail. Since version 3 the runner derives it: a
fresh install has no stored messages, so a canary hit is `typed_prompt` and no
hit is `unknown`.

Then:

```bash
make session-check APP=APP-07
```

which prints the tier, canary hits, TLS failures, and the computed
`consent_before_first_ai_call`.

---

## Recording the session

`data/sessions/session_log.csv`, one row per app:

| Column | Notes |
|---|---|
| `app_id`, `date`, `ios_version`, `app_version` | |
| `start`, `end`, `minutes` | Timer; `minutes` computed |
| `canary` | From `make canary` |
| `att_prompt_shown`, `att_text_file` | |
| `ai_consent_shown`, `ai_consent_text_file` | |
| `consent_timestamp` | **Stamped by keypress**, never typed after the fact |
| `disclosure_specificity`, `consent_affirmativeness`, `ai_consent_dark_patterns` | `make consent-classify`, from the screenshot |
| `text_payload_kind` | Derived from the canary hit (step 3) |
| `first_ai_flow_timestamp` | Computed from the capture |
| `consent_before_first_ai_call` | Computed: `true` / `false` / `no_consent_screen` / `unknown` (`unknown` inside the 3 s margin) |
| `tls_failures_observed` | Count; hosts in the summary |
| `testable` | `false` triggers substitution — **but see below** |
| `substitution_needed`, `notes` | Reason, with an X-code |

> **`testable = false` is not the same as Tier 3.** An app that pins its
> certificates *is* testable — it was installed, exercised, and produced a
> finding. It stays in the sample as `tier3_unresolved`. Only an app that could
> not be exercised at all (no account obtainable, region-locked, crashes on
> launch) is untestable and substituted. Substituting pinned apps would select
> the sample toward interceptable ones and inflate the headline compliance rate
> by construction.

## Timing

`make pilot-report` reports mean, median and max minutes per app and lists any
session over the 20-minute budget (`config/capture.yaml`).

**Stopping rule, fixed 2026-10-20.** If **3 or more of the first 5 sessions** end
Tier 3, the report prints a stop recommendation and names the likely cause read
from the capture summaries — no flows at all (proxy off, or bypass), Apple's
own hosts failing TLS (CA not fully trusted), the app's hosts rejecting the
certificate (pinning), or decrypted flows with no AI signal. Most of the first
sessions ending unresolved is far more often the rig than the apps.

**Consent ordering.** The consent stamp is a keypress, a human reaction. When it
and the first AI-bound flow are less than 3 seconds apart,
`consent_before_first_ai_call` is recorded `unknown`, never `true` or `false`.

## If something goes wrong

| Symptom | Reading | Action |
|---|---|---|
| Every host fails TLS, including Apple's | Setup error, not pinning | Re-check Certificate Trust Settings; restart the session |
| Only the app's own hosts fail TLS | **T3a — pinning** | Record it. Do not attempt a bypass. Finish the remaining steps. |
| App works but **no flows at all** captured | **T3c — proxy bypass suspected** | NOT a clean negative. Retest with VPN-based transparent interception before recording T3c. |
| App refuses to run with a proxy configured | **T3d** | Record and finish. |
| Canary never appears in any flow | Either the content did not leave, or it left encoded | Check the summary's Tier 2 signals; record which. |
| Forgot the consent keypress | Ordering unmeasurable | Record `unknown`. Do **not** reconstruct a timestamp. |
