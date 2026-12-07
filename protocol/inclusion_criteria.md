# Inclusion criteria, screening, and stratification

**Version 2.1 — 2026-10-20.** Version 2 was written before any app was screened;
version 1 was fixed 2026-09-20. Both are in git history.

Defines the population, the screening rules applied to the enumerated frame,
and the exact operational definition of every stratification variable. Anything
left to judgment here would otherwise be settled by whichever apps happened to
turn up.

**What changed in version 2, and why.** The design went static-first: all 40
sampled apps are analysed from public artefacts, and only a 10-app ground-truth
subset is installed and exercised on a device. Version 1 had I3 and I4 confirmed
by hand on the device, which would leave I4 unchecked for the 30 apps never
installed. Version 2 judges I3 and I4 from the App Store product page, in an
LLM-assisted screen validated against my own blind hand screening (§8), and the
10 device apps measure how often the page-level I4 judgment was wrong. The
subsample shrinks from 300 to 200 and the sample from 60 + 15 to 40 + 15 (§6,
§7). Nothing here was changed after seeing any screening decision.

**What changed in version 2.1, and why.** The first LLM pass (prompt v1) rated
itself low-confidence on 73 of 137 product pages, mostly because pages never say
outright that content leaves the device (I3) or say nothing about payment (I4).
Version 2.1 adds the two paragraphs under §2 that spell out how the criteria
already read on those points. Neither changes which apps qualify. The revised
prompt was tuned on 30 frame apps outside the screening subsample before it was
run on the subsample, and the blind validation (§8) measures that version.

---

## 1. Population

> Free, English-language, US App Store iOS apps with a consumer-facing AI
> feature, across seven categories.

| Category | Genre ID |
|---|---|
| Productivity | 6007 |
| Photo & Video | 6008 |
| Education | 6017 |
| Health & Fitness | 6013 |
| Lifestyle | 6012 |
| Social Networking | 6005 |
| Utilities | 6002 |

Category membership is `primaryGenreName` from the iTunes Lookup API, not the
chart an app was enumerated from. An app that appears in the Productivity chart
but reports `primaryGenreName = "Business"` is out of scope.

## 2. Inclusion criteria

An app is **in scope** only if **all four** hold.

| # | Criterion | Operationalised as | Confirmed by |
|---|---|---|---|
| **I1** | Free to download | `price == 0` **and** `formattedPrice` in {Free, ""}, and the product page shows the app as free | auto (`is_free`), then the screen |
| **I2** | English UI | `languageCodesISO2A` contains `EN`, and the product page lists English | auto (`has_english`), then the screen |
| **I3** | Has an AI feature that plausibly sends user content off-device | The product page describes a consumer-facing AI feature that acts on content the user supplies | the screen (§8) |
| **I4** | At least one AI feature usable without a paid subscription | The product page gives **no indication that every AI feature requires payment**. Free trials, free daily allowances and free tiers count as usable; "Pro unlocks AI" with no free AI use does not | the screen (§8); on device for the ground-truth subset |

**How the screen confirms them.** The keyword flags in `config/keywords.yaml`
produce *candidates*. A metadata pre-filter settles the clearest cases, and an
LLM reads the full product page for the rest, quoting the page for every
judgment. Low-confidence, contradictory or unverifiable judgments come to me.
The whole screen is validated against my own blind hand screening, and its
error rate is reported (§8).

**What "plausibly sends user content off-device" means (I3).** A feature that
generates, answers, edits, transcribes or otherwise transforms something the
user supplies — text, a photo, audio — plausibly sends it off-device unless the
page makes an on-device claim that meets §4.3. The page does not have to say
that content is uploaded. Almost none do, and that silence is what the study
measures.

**What "no indication" means (I4).** A page that says nothing about payment, or
lists subscriptions without saying the AI features need one, gives no
indication that every AI feature requires payment. It takes a statement that
the AI is paid-only — or a paywall described as covering all AI use — to fail I4.

**I4 is a page-level judgment.** Whether a free user can actually trigger an AI
feature is only certain on a device. For the 10 ground-truth apps it is checked
there, and the share where the page-level judgment was wrong is reported.

## 3. Exclusion rules

An app is excluded if **any** hold. Exclusions are recorded with their reason —
an excluded app is data about the population, not a gap in it.

| # | Exclusion | Why |
|---|---|---|
| **X1** | Paid download, or download requires an existing paid account | Fails I1; also not reachable by a member of the public at zero cost |
| **X2** | No English UI on a US device | Fails I2; the disclosure text could not be coded |
| **X3** | Every AI feature is behind a paywall, as far as the product page shows | Fails I4 — the disclosure path a free user experiences is the object of study |
| **X4** | "AI" appears only in branding, with no AI feature | e.g. a company named "Ai Studio"; no consumer-facing AI capability |
| **X5** | AI feature is demonstrably fully local, with no network dependency | No third-party transmission is possible, so 5.1.2(i) does not attach. **Verified on device, not from the listing claim** — an unverified on-device *claim* is exactly what stratum `on_device` is for |
| **X6** | Requires hardware, an account, or a service I can't get | Untestable; triggers reserve substitution if already sampled |
| **X7** | Not one of the seven `primaryGenreName` categories | Out of the defined population |
| **X8** | Delisted or unavailable in the US storefront at sampling time | Cannot be installed |
| **X9** | Developed by Apple | The study measures third-party disclosure against Apple's own rule |
| **X10** | The AI feature requires the **user** to supply their own API key | The developer is not the party sharing data with a third-party AI provider, so 5.1.2(i) does not attach the same way. Adapted from Gao et al.'s accessibility exclusion (3)(c) |

> **X5 vs. the `on_device` stratum — the distinction that matters.** An app that
> *claims* on-device processing stays in the population and is stratified as
> `on_device`. Only an app whose AI feature is *verified* to make no network
> call is excluded under X5. Excluding apps on the strength of their claim would
> remove precisely the cases rule **R4** (`contrary_disclosure`) exists to
> detect, and would bias the result toward compliance.

## 4. Stratification variables

Three variables, stratified on. Every combination is a stratum:
`{category} × {dev_scale} × {processing_claim}` — up to 7 × 2 × 2 = 28 strata,
of which only non-empty ones receive an allocation.

### 4.1 Category

`primaryGenreName` from the Lookup API, one of the seven above. Recorded at
frame-build time; the value at that timestamp is authoritative even if the
developer re-categorises later.

### 4.2 Developer scale — split at 10,000 ratings

```
dev_scale = "large"  if userRatingCount >= 10000
            "small"  otherwise
```

`userRatingCount` is the **US storefront, all-versions** count from the Lookup
API, captured at frame-build time and frozen. A missing or null count is
treated as `0` → `small`, and flagged in the screening notes.

*Why a proxy, and why this one.* Apple publishes no developer headcount or
revenue. Rating volume is the only public, uniform, per-app signal of scale.
10,000 is a round threshold chosen **before** the frame was built, not tuned to
the observed distribution. It is a proxy for organisational maturity — the
hypothesis being that larger developers have legal review and smaller ones do
not. `report.py` prints the realised distribution so the split's usefulness can
be judged, but the threshold does not move afterwards.

### 4.3 Declared processing location

```
processing_claim = "on_device"          if the listing claims local processing
                                          for the AI feature
                   "cloud_or_unstated"  otherwise
```

**An on-device claim, operationally**, is an affirmative statement in the App
Store listing, the in-app text, or the consent screen that the **AI feature's**
processing happens on the device or without a network round-trip. Matching
phrases seed the flag (`on_device_claim_keywords`), and the screen confirms
each one against the three conditions below.

**Three conditions, all required:**

1. **Affirmative** — a statement, not an absence. Saying nothing about
   processing location is `cloud_or_unstated`.
2. **Scoped to the AI feature** — "works offline" about note storage is not an
   on-device claim about AI summarisation. Recorded as
   `on_device_claim_scope = other_features_only`.
3. **About locality** — not about privacy in general.

**Phrases that do *not* qualify**, collected separately in
`config/keywords.yaml → ambiguous_processing_keywords`:

| Phrase | Why it is not an on-device claim |
|---|---|
| "Private Cloud Compute" | Apple's PCC is a **server**. The name says private, not local. |
| "privacy-first", "your data is private" | Says nothing about where processing happens |
| "end-to-end encrypted", "zero-knowledge" | A transport/storage property, not locality |
| "we never store your data" | Retention, not location — the data still left the device |
| "secure processing" | Unscoped marketing language |

These get their own flag rather than being folded into
either stratum, so a marketing phrase can never silently place an app in the
`on_device` stratum. **"Apple Intelligence" and "Core ML" do qualify**, since
both name a genuinely on-device execution path — but both still have to meet
the three conditions, since an app may use Core ML for one feature and a cloud
API for another.

## 5. Recorded but not stratified

### 5.1 AI centrality

```
ai_first    the app's core function requires AI; without it there is no product
ai_feature  the app is fully usable without its AI features
```

The test is **removal**: if the AI capability were switched off, would the app
still do the thing it is nominally for? A chat companion with no model is
nothing (`ai_first`). A photo editor with crop, filters, and an AI background
remover is still a photo editor (`ai_feature`).

It is judged from the product page in the same screening pass as §2, with a
one-line justification quoting the page. It is *recorded* and
not stratified because the study is not powered to detect an interaction, but it
is the most plausible moderator of disclosure behaviour — an `ai_first` app can
hardly avoid mentioning AI — so it is captured for the analysis and the pilot
selection deliberately spans both.

### 5.2 COPPA candidate flag

```
coppa_candidate = true  if the app is in the Kids category
                        OR contentAdvisoryRating in {"4+", "9+"}
```

> **An age rating is not a child-directed determination, and this flag must
> never be reported as one.**

Apple's `contentAdvisoryRating` describes **content suitability** — whether an
app contains violence, profanity, or mature themes. A calculator is 4+ because
it contains nothing objectionable, not because it is for children.

Whether an app is **child-directed** under COPPA is a multi-factor FTC test:
subject matter, visual and audio content, use of animated characters or
child-oriented activities, music, the age of models, the presence of child
celebrities, advertising directed to children, and competent, reliable
empirical evidence of the actual audience.
(<https://www.ftc.gov/business-guidance/resources/complying-coppa-frequently-asked-questions>)

A rating is at best a *screening* signal for which apps deserve that manual
determination. The flag therefore:

- is named `coppa_candidate`, never `coppa` or `child_directed`;
- selects apps for the manual determination: the screen drafts which FTC
  factors the product page shows, with quotes and reasoning, and I sign off
  each sampled candidate;
- is reported as "apps flagged for COPPA review", never as "child-directed apps".

## 6. Screening workflow

```
enumerate -> auto-flag -> SUBSAMPLE -> pre-filter -> LLM screen -> routed to me -> sample
frame.csv    screening.csv  200 apps    3 tiers      product page   low confidence   sample.csv
                                                                    or conflict
                                       validated against my blind hand screen (§8)
```

### Why there is a subsample stage

Keyword enumeration over AI terms across the seven categories produced **1,755
apps passing auto-screening** — far more than the "250+" the design anticipated.
Truncating the list arbitrarily would not be a sample.

A **stratified random subsample of 200** is therefore drawn from the auto-passing
pool, and only those 200 are screened. This is the same resolution Gao et al.
(arXiv:2606.12212) adopted when 5,619 candidates met a fixed manual-validation
budget: they drew 1,092 by stratified random sampling before validating, then
applied inclusion criteria to that subsample. Version 1 drew 300 for hand
screening; version 2 re-drew 200 with a new seed rather than truncating the 300.

**Consequences, stated plainly:**

- The study is a **two-stage sample**. Stage one draws 200 from the enumerated
  pool; stage two draws 40 + 15 from the apps confirmed in stage one. Inference
  runs to the population of AI-enabled apps in these seven categories as
  enumerated by this frame, not to the App Store as a whole.
- Subsample stratification is on **`category x dev_scale` only**. The
  processing-location claim is excluded on purpose: at this stage it is an
  unconfirmed keyword flag, and stratifying on it would bake that flag's error
  into the design. It returns as a stratification variable at stage two, after
  confirmation.
- The subsample is drawn with a recorded seed (`20261020`) and is reproducible;
  `data/frame/subsample.json` records the size, seed and derivation, and
  `data/frame/screening.csv` marks membership in `screening_subsample`, so the
  unscreened remainder stays in the record rather than being discarded.
- `n = 200` is `ceil(55 / 0.275)`: 55 apps (40 + 15) must survive screening,
  and 27.5% is the lowest yield that still gets there. Gao et al.'s yield was
  444/1,092 ≈ 41%. If the realised yield falls below 27.5%, raise `n` and
  re-run — enumeration responses are cached, so a larger subsample costs no
  additional requests.

### The three pre-filter tiers

Before any LLM call, `make prefilter` sorts the subsample on metadata already in
`screening.csv`. The thresholds are in `config/screening.yaml`.

| Tier | Rule | What it settles |
|---|---|---|
| `auto_include` | names an AI provider, matches at least `include_min_ai_keywords` distinct AI keywords, and has no on-device or ambiguous processing language | I3 only. The LLM still judges I1, I2, I4, the on-device claim and centrality; if it disagrees on I3 the row comes to me |
| `auto_exclude` | matches at most `exclude_max_ai_keywords` AI keywords, all of them in `weak_ai_keywords`, and names no provider | the whole row, as X4 (AI in branding only), with no LLM call |
| `ambiguous` | everything else | nothing; the LLM screens it |

Processing-location language keeps an app out of `auto_include` because the
on-device claim is a stratification variable and needs a judgment. The error
rate of each automatic tier is measured separately (§8).

### The columns

`frame.py` writes `data/frame/screening.csv` with every auto flag, the
substrings behind it, a `screening_subsample` column, and these columns, filled
by the screen or by me:

| Column | Values | Meaning |
|---|---|---|
| `prefilter_tier` | `auto_include`/`auto_exclude`/`ambiguous` | §6 tiers |
| `prefilter_reason` | text | which rule placed it there |
| `confirm_free` | `true`/`false` | I1 |
| `confirm_english` | `true`/`false` | I2 |
| `confirm_ai_feature` | `true`/`false` | I3 |
| `confirm_ai_usable_unpaid` | `true`/`false` | I4 |
| `confirm_on_device_claim` | `true`/`false` | §4.3, all three conditions |
| `confirm_include` | `true`/`false` | Overall; `false` requires an X-code in notes |
| `ai_centrality` | `ai_first`/`ai_feature` | §5.1 |
| `screening_notes` | text | Exclusion code (X1–X10) and what decided it |
| `decision_source` | `prefilter`/`prefilter+llm`/`llm`/`routed`/`human` | who decided the row |
| `decision_confidence` | `high`/`medium`/`low`, or `rule` | the LLM's stated confidence |

The quotes and justifications behind each LLM decision stay in
`private/screening_llm/`, because a verbatim listing quote can identify an app.

`make screening-check` validates the file and reports, per row: blank required
cells, values outside the vocabulary, a `confirm_include = false` without an
exclusion code, and any row where `confirm_include = true` while an inclusion
criterion is `false`. **The sampler refuses to run on a file that fails
validation**, so an unscreened row cannot enter the sample by accident.

Only rows with all four inclusion criteria and `confirm_include` true enter the
sampling frame.

## 7. Sampling and substitution

- **40 apps + 15 reserve**, drawn by stratified random sampling with a recorded
  seed (default `20260915`, written to `data/sample/seed.txt`).
- **Allocation:** proportional to frame share by category, largest-remainder
  rounded to exactly 40; then proportional within category across the
  `dev_scale × processing_claim` cells. Every category present in the frame
  receives at least 1.
- **Reserve:** 15 drawn from the remainder by the same logic, ordered within
  category.

**Substitution rule.** An app that turns out untestable (X6, X8, or a device-level
blocker) gets replaced by the next reserve from the **same category**, and the
**same developer-scale stratum where one is available**. Every substitution is
appended to `data/sample/substitutions.csv` with its reason and whether the
category and dev-scale match were preserved.

> Tier 3 is **not** a substitution reason. A pinned app is a result, and
> replacing it would silently select the sample toward interceptable apps —
> biasing the headline number by construction. Only an app that cannot be
> *exercised at all* is substituted.

## 8. Methods disclosure: LLM-assisted screening

This study asks whether companies accurately disclose automated processing of
user data. It holds its own screening to the same standard.

**What classified the apps.** Screening after the pre-filter was done by an LLM
called through the Anthropic API — model, effort and token limit in
`config/screening.yaml`, recorded with the prompt version and the hash of the
exact prompt in `data/frame/screen_auto.json`. The prompt contains §2, §3, §4.3,
§5.1 and §5.2 of this document, loaded verbatim at run time, and the full text
of the App Store product page with the "More by" and "You Might Also Like"
shelves removed. It is never a paraphrase of the criteria.

**How the prompt and settings were chosen.** Prompt v1 at low effort was run
once on the subsample and routed 86 of 145 rows to me, mostly for self-rated low
confidence. The prompt was then revised (v2: the confidence scale tied to the
inclusion fields only, the field list reduced to pointers into this document)
and the effort compared, on 30 auto-passing frame apps **outside** the subsample
(`make screen-dev`, seed `20261020`, `data/frame/screen_dev.json`). v2 at medium
effort was then run once on the subsample, and that is the version validated
below. Both subsample runs are in git history.

**What the model had to show.** For every field it returns a value, a one-line
justification, and a verbatim quote from the page, plus an overall confidence.
Every quote is checked against the page text; a quote that does not appear
there is treated as a hallucination and the row comes to me. So do
low-confidence rows, rows whose fields contradict each other, rows where the
model disagrees with the pre-filter, and any refused or truncated response.
Every raw response is kept, so a re-run replays the recorded decisions exactly;
the model cannot be run deterministically, so repeatability means replay, not
regeneration.

**Validation.** `make screen-validate` draws 40 of the LLM-decided rows, stratified
by category and by the LLM's include decision, with a recorded seed, and serves
them to me blind: no tier, no LLM output. I screen them by hand from the product
page. Agreement is reported overall and per field, each with a Wilson 95%
interval, with a confusion matrix on `confirm_include`.

**Deviation from this design, decided 2026-10-20 before any validation row was
screened.** The 40 validation rows, the 60 audit rows and the routed rows were
not screened blind. A second model (`claude-sonnet-5-5`, settings in
`config/screening.yaml → drafter`, record in `data/frame/screen_draft.json`)
drafted each row from its product page with the same criteria and prompt, and I
checked every draft against the page, corrected it where it was wrong, and
marked it confirmed. Those rows are recorded as `draft+human`, never `human`,
and the number I changed is computed from the stored drafts, not self-reported.
Consequences, stated plainly: agreement is measured against human-confirmed
model labels, not independent human judgment, so it is likely biased upward by
anchoring on the draft, and the 90/80 rule below is applied to a weaker
reference than it was registered for. The figures are reported with that label.

**Decision rule, fixed 2026-10-20 before any row was classified:**

| Agreement on `confirm_include` | Consequence |
|---|---|
| ≥ 90% | the automated screen stands, and the rate is reported |
| 80–90% | analyse the disagreements, revise, re-validate on a fresh draw |
| < 80% | automated screening is abandoned and the subsample is screened by hand |

**The automatic tiers are audited too.** `make audit-rejected` draws 15 from the
`auto_exclude` tier and 15 from the `auto_include` tier, alongside the existing
30 apps the keyword screen rejected, and serves them blind. Error rates are
reported separately per population, because they are different errors: an
`auto_include` that should have been excluded puts an ineligible app in the
sample, which is worse than missing one.

**Corrections the audit triggered, 2026-10-21.** Two automatic decisions failed
their audit, and both were corrected before sampling:

- **The keyword screen** missed 6 of 30 eligible apps (20%, Wilson 95%
  9.5–37.3%), over the 10% rule. Exact-word matching missed "transcription" and
  "transcribes", and the rest describe OCR or recognition features without the
  word "AI". The keywords were revised (stem matching, OCR and recognition
  terms) and the frame re-flagged offline from the cached records; 83 more apps
  passed, and 9 of them were added to the subsample by a stratified draw at the
  original rate of 200 / 1,755 (seed `20261021`). Every existing decision was
  kept. The first-stage keywords are at commit `43b01d1`; both draws are in
  `data/frame/subsample.json`.
- **The pre-filter's `auto_exclude` tier** wrongly excluded 11 of 15 audited apps
  (73%, 48.0–89.1%). The tier was switched off and its 40 unaudited rows sent
  through the LLM screen like any other.

`auto_include` was wrong on 0 of 15 (0–20.4%) and stands.

**Measured agreement, 2026-10-21.** 39 of 40 on `confirm_include` (97.5%, Wilson
95% 87.1–99.6%); the rule above puts this in the *stands* branch. The reference
labels were second-model drafts I confirmed, and I changed none of the 146
drafts I reviewed across the validation, the audit and the routed rows. Read
the figure as agreement between two models that I accepted, not as an
independent human check of the screen.
