# Manual steps

Everything in the pipeline a machine can't do, with the command that tells me
what's still missing or malformed. The validators are safe to run over and over
and report per-row problems rather than one pass/fail.

---

## 1. Device setup (once per capture session)

**Checklist**

- [ ] iPhone on the same Wi-Fi network as this machine
- [ ] Wi-Fi → (i) → Configure Proxy → Manual → the LAN IP and port `doctor` printed
- [ ] `http://mitm.it` in Safari → install the profile
- [ ] Settings → General → VPN & Device Management → install
- [ ] **Settings → General → About → Certificate Trust Settings → mitmproxy ON**
- [ ] Profile SHA-256 matches the fingerprint `doctor` printed

**Validator**

```bash
make doctor          # environment, CA fingerprint, gitignore, configs
make validate-rig    # proves TLS interception works — no phone needed
```

> Skipping the Certificate Trust step makes every TLS flow fail, which is
> indistinguishable from certificate pinning and would be recorded as a Tier 3
> finding that is really a setup error.

---

## 2. Screening: the parts that come to me

The 200-app subsample is screened automatically (`make prefilter`, then
`make screen-auto`; see `protocol/inclusion_criteria.md` §6 and §8). Three things
come back to me.

**Routed rows.** Low-confidence, contradictory or unverifiable LLM decisions land
in `private/screening_worksheet.csv`, with the reason and the LLM's draft beside
each.

- [ ] Screen each from its product page by `inclusion_criteria.md` §2–§3; fill the
      six `confirm_*` columns, `ai_centrality` for included apps, and an X-code in
      `screening_notes` for excluded ones
- [ ] `make screening-import` — validates and copies complete rows in, marked
      `decision_source = human`

**The blind validation (40 apps, one sitting).**

- [ ] `make screen-validate` — draws 40 LLM decisions into
      `private/validation_blind.csv`, with no tier and no LLM output
- [ ] Screen each the same way, without looking anything up in the repo
- [ ] `make screen-validate` again — scores agreement and prints the branch
      (stands / revise / abandon)

**The error audit (60 apps, same sitting if possible).**

- [ ] `make audit-rejected` — 30 keyword-rejected apps plus 15 from each
      automatic pre-filter tier, blind, in `private/rejected_audit_worksheet.csv`
- [ ] Screen each the same way; `make audit-rejected` again scores each
      population separately

**Validator**

```bash
make screening-import   # worksheet: what's missing or malformed, per row
make screening-check    # screening.csv: the gate the sampler enforces
```

**The sampler refuses to run until `screening-check` passes.**

> `confirm_on_device_claim` is a *stratification* variable, not a criterion. An
> app that makes no on-device claim is perfectly eligible — it belongs in the
> `cloud_or_unstated` stratum. Fill it in either way.

---

## 3. Privacy Labels

The scraper handles these automatically. Only apps it cannot resolve need you.

**Checklist**

- [ ] `make labels` (cached, rate-limited)
- [ ] `make labels-validate` — check the recorded count and any vocabulary errors
- [ ] `make labels-worksheet` if any app is unresolved; fill
      `private/privacy_labels_manual.csv` using the generated
      `private/privacy_labels_vocabulary.md`
- [ ] Re-run `make labels-validate`

**Validator**

```bash
make labels-validate
```

Rejects anything outside Apple's controlled vocabulary, and separately counts
apps declaring *Data Not Collected*, apps declaring no *User Content*, and apps
publishing **no label at all** — three different things that must never be
merged.

---

## 4. Running an interaction session

**Checklist** — the ten steps are in `protocol/interaction_script.md`.

- [ ] `make preflight APP=APP-07` — app is in the sample, not already done,
      canary logged, capture directory writable, port free, loopback
      interception works, and the phone loads an HTTPS page through the proxy
      (which proves the proxy setting and CA trust). Do not start on a FAIL.
- [ ] Delete any prior install
- [ ] `make capture APP=APP-07` (one app) **or** `make capture-batch` (works
      through the sample, skipping done apps, preflight before the first)
- [ ] Screenshot every data/AI/privacy screen during onboarding
- [ ] ATT prompt: record verbatim, choose **Ask App Not to Track**
- [ ] AI consent screen: record verbatim, **press the key at the moment you tap
      accept**, then accept
- [ ] Trigger the primary AI feature with the canary in the prompt
- [ ] Second AI feature, test image, settings, privacy policy, background/resume
- [ ] Stop the capture

Four judgement calls get recorded during the session, and `make pilot` prompts
for each at the point it's observable:

| Variable | When | Values |
|---|---|---|
| `disclosure_specificity` | Step 3, screen still up | `names_ai_and_recipient`, `names_ai_generic_recipient`, `generic_third_party`, `policy_link_only`, `none` |
| `consent_affirmativeness` | Step 3 | `affirmative_optin`, `notice_only_continue`, `pre_checked`, `forced_no_choice`, `none` |
| `ai_consent_dark_patterns` | Step 3 | `complete`, `ambiguous`, `misleading`, `incentive`, `other` |
| `text_payload_kind` | Step 10, from the captured body | `typed_prompt`, `stored_messages`, `both`, `unknown` |

**Validator**

```bash
make session-check APP=APP-07   # one session
make session-check              # done / partial / not started for every app
```

A session is **done** only with a `session_summary.json`, a session log row
with an end time, and at least one flow. Anything less is **partial** and is
not counted. Ctrl-C during a session leaves it partial; re-running that app
moves the old attempt to `captures/APP-07.partial-<time>/` and starts clean.
Re-capturing a done app needs `FORCE=1`.

Prints tier, canary hits, TLS failures, and the computed
`consent_before_first_ai_call`, and warns loudly if the session captured zero
flows — which is proxy bypass, not a clean negative.

> If you forget the consent keypress the variable is recorded `unknown`. Do not
> reconstruct a timestamp: it decides rule R10 and is measured in seconds.

---

## 5. IPA acquisition

**Checklist**

- [ ] `brew install ipatool`
- [ ] `ipatool auth login -e <your-apple-id>` — interactive, 2FA.
      **No credential goes anywhere near this repo.**
- [ ] Download each app to `private/ipa/APP-NN.ipa`
- [ ] `make static-scan`

**Validator** — `make ipatool-instructions` prints the exact commands with the
app IDs filled in; `make static-scan` reports which IPAs are missing.

---

## 6. Intracoder consistency (later)

**Checklist**

- [ ] `make recode` writes `private/recode_blind.csv` for 15 apps
- [ ] Re-read each archived consent text and fill the `recode_*` columns
      **without** looking at the `original_*` columns
- [ ] `make recode` again to score agreement

**Validator** — the second run writes
`data/coding/recode_agreement.json` and flags an agreement rate below 0.80.

---

## Running order

```
make doctor  →  make validate-rig  →  make validate-capture   ← GO/NO-GO, before any screening
      ↓
make prefilter  →  make screen-auto  →  [routed rows]  →  make screening-import
      ↓
make screen-validate  →  [blind 40]  →  make screen-validate     ← stands / revise / abandon
make audit-rejected   →  [blind 60]  →  make audit-rejected
      ↓
make screening-check  →  make sample  →  make labels  →  make labels-validate
      ↓
make pilot  →  make pilot-report   ← scoping decision
      ↓
make preflight APP=…  →  make capture-batch   (resumable)  →  make session-check
      ↓
make verify-codebook  →  make code  →  make report
```

`make status` shows how far each stage has got at any point.
