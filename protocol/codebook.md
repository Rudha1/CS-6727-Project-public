# Disclosure codebook

**Version 1 — fixed 2026-09-20, before data collection.**
Machine-readable mirror: [`config/codebook.yaml`](../config/codebook.yaml).
`make doctor` asserts the two agree on rule IDs and severity ranking.

---

## 1. What gets coded

The **coding unit is one observed `(data_type, recipient_category, purpose)`
triple**, not an app. A single app typically produces several: a text prompt to
an AI provider, an image upload to the same provider, an account identifier
travelling alongside.

Coding a triple asks one question in three parts:

> For this data type, reaching this recipient, for this purpose — did the app
> (a) declare it in the App Store Privacy Label, (b) disclose the third-party AI
> sharing in-app before the first transmission, and (c) obtain affirmative
> permission first?

**App-level rollup: the most severe triple code wins**, reported alongside the
triple count. An app with four compliant triples and one `under_disclosed`
triple is an `under_disclosed` app with `n_triples = 5`. The rollup is
deliberately unforgiving: a disclosure regime that is accurate about four data
types and silent about a fifth has not disclosed the fifth.

## 2. The five codes

Ordered by severity, which is what the rollup uses.

| Severity | Code | One-line meaning |
|---:|---|---|
| 4 | `contrary_disclosure` | The app says something that observed behaviour contradicts. |
| 3 | `under_disclosed` | The app is **silent**, not wrong. |
| 2 | `inadequate_ambiguous` | A disclosure exists but is too generic, too late, or not permission. |
| 1 | `indeterminate` | Tier 3, or a missing coding input. No determination possible. |
| 0 | `compliant` | Declared, disclosed in-app before transmission, and consented to first. |

The `under_disclosed` / `contrary_disclosure` boundary is the one that carries
the most analytic weight, so it is stated plainly: **silence is
`under_disclosed`; an affirmative claim that the traffic contradicts is
`contrary_disclosure`.** "We do not collect your data" is a claim. Saying
nothing at all is not.

## 3. Decision rules

The rules form an **ordered decision list**. The first rule whose condition
holds fires, and no later rule is evaluated for that triple. Every coded triple
records the rule ID that produced it in
[`data/coding/coding_log.csv`](../data/coding/coding_log.csv), which is the
audit trail: no code exists in this study without a citable rule.

Evaluation order:

```
R1 → R2 → R3 → R4 → R10 → R5 → R6 → R7 → R8 → R11 → R14 → R9 → R15 → R12 → R13
```

That order encodes three commitments. **Tier 3 is checked first** (R1), so an
unmeasurable app is never accidentally coded as anything else. **Contrary
disclosures are checked before omissions** (R2–R4, R10 before R5–R6), because an
app that both omits a data type *and* claims "Data Not Collected" should be
recorded for the claim. **Compliance is checked last** (R12), so `compliant` is
only ever reached by falling through every failure mode.

### Gate

| Rule | Code | Condition |
|---|---|---|
| **R1** | `indeterminate` | Evidence tier is Tier 3 — TLS interception failed for the hosts that would carry inference traffic, or payloads were opaquely encoded. |

*Rationale.* No determination is possible without observing the flow. This is a
finding about the **measurability** of the app, not about its compliance, and
it is reported separately from R13.

### Contrary disclosure

| Rule | Condition |
|---|---|
| **R2** | The Privacy Label carries the whole-app **"Data Not Collected"** declaration, yet a flow to an `ai_inference` host was observed carrying user content. *Requires a canary hit.* |
| **R3** | The observed data type is declared **only** under "Data Not Linked to You", yet the request carrying it also carried an account identifier, a persistent user ID, or an authenticated session bound to the test account. |
| **R4** | The app claims **on-device or offline processing for the exercised feature** — in the listing, in-app text, or the consent screen — yet an outbound inference call carrying user content was observed for that same feature. *Requires a canary hit.* |
| **R10** | An in-app AI consent or disclosure screen was shown, but the **first `ai_inference` flow carrying user content precedes the consent timestamp**. |

*R2 was narrowed.* An earlier draft also fired R2 when the label declared other
data but omitted User Content. That is wrong: Apple's label has no per-category
"not collected" control, so **omitting a category is silence, not a claim** —
and silence is R5/R6. The omission case is still counted and reported as a
contrary-disclosure *candidate* (`label_meta.declares_no_user_content`), which
is what the design brief asked for, but it does not by itself produce a
`contrary_disclosure` code. See decision 5.

*R4 scope note.* The claim must attach to the **exercised feature**. "Some
features work offline" is not an on-device claim about the AI feature. Phrases
that sound local but are not — Private Cloud Compute, "privacy-first",
"end-to-end encrypted" — are collected separately in
`config/keywords.yaml → ambiguous_processing_keywords` precisely so they cannot
silently place an app in the `on_device` stratum or trigger R4.

*R10 rationale.* Guideline 5.1.2(i) requires permission **before** sharing.
Soliciting permission for a transmission that already occurred is not a
defective disclosure but a false one: the screen represents the sharing as
prospective and conditional when it was neither.

> **⚠️ R10 is flagged open for refinement.** The alternative reading codes this
> `inadequate_ambiguous` — a disclosure does exist, and is merely mistimed. This
> codebook takes the stricter reading because the *ordering is the guideline's
> operative requirement*. **Decide before coding begins.** Under the bounds-rule
> discipline this choice is not revisable once results are seen.

### Under-disclosed

| Rule | Condition |
|---|---|
| **R5** | The observed data type appears in **no** Privacy Label section and in **no** in-app disclosure. |
| **R6** | The observed data type **is** declared in the label, but third-party AI sharing — or the recipient category — is named nowhere: not in the label, not in-app, not in the listing, not in the privacy policy. |

*R6 rationale.* Declaring that data is *collected* does not disclose that it is
*shared with a third-party AI provider*. 5.1.2(i) attaches to the sharing.

### Inadequate / ambiguous

| Rule | Condition |
|---|---|
| **R7** | An in-app disclosure exists and preceded transmission, but refers only to "third-party services", "our partners", "service providers" or equivalent — without identifying AI processing or the recipient category. |
| **R8** | Third-party AI sharing is disclosed **only** in a linked privacy policy, or only in a settings screen reachable after the feature has been used. |
| **R11** | A specific in-app disclosure preceded transmission, but the screen does not obtain **affirmative permission**: notice-only with a single "Continue"/"Got it", a pre-checked opt-in, or acceptance as the only path forward. |
| **R14** | A specific in-app disclosure naming AI sharing preceded transmission, but the Privacy Label does not declare this data type **at all**. |
| **R9** | Same, except the label *does* declare the data type — just not under any purpose consistent with AI inference (App Functionality, Product Personalization, Other Purposes). The usual shape is User Content declared solely under Analytics. |
| **R15** | Everything else is in order, but the disclosure names AI processing **without identifying the recipient**. |

*R14 vs R5/R6.* An app with a good in-app disclosure but no label entry is not
*silent* — R5 and R6 both require absence from the label **and** any in-app
disclosure. It has made an inaccurate declaration rather than no declaration.
It still matters, because the Privacy Label is the only thing a user sees
**before downloading**, and an in-app screen cannot do that job. R14 exists so
the coding log says that, rather than reporting it as a purpose problem.

*R15 turns on one word.* 5.1.2(i) requires disclosing **where** personal data
will be shared, not merely that it is shared — and 5.1.1(i) separately requires
the privacy policy to identify the third parties. "Your text is sent to an AI
service" does not answer where. Because "where" could also be read as *what
sort of party*, `report.py` reports a lenient compliance rate beside the strict
one; both readings were pre-registered together.

### Compliant

| Rule | Condition |
|---|---|
| **R12** | All three hold: the data type is declared under an AI-consistent purpose; an in-app disclosure that names third-party AI sharing **and identifies the recipient** was shown before first transmission; and affirmative consent preceded the first observed `ai_inference` flow carrying user content. |

### Fallback

| Rule | Condition |
|---|---|
| **R13** | A required coding input is missing — no label recorded, no session-log row, a consent screen whose text was not archived — so no rule above can be evaluated. |

*R13 is a data-collection defect, not a finding about the app.* `report.py`
lists R13 separately from R1 so that "we could not intercept this app" and "we
failed to record something" are never conflated, and neither is ever silently
treated as compliance.

## 4. Coder inputs

Four of these are judgment calls I record by hand. Each is a controlled
vocabulary, not free text, so the coder is reproducible.

| Variable | Recorded by | Values |
|---|---|---|
| `disclosure_specificity` | Me, from the archived consent text | `names_ai_and_recipient`, `names_ai_generic_recipient`, `generic_third_party`, `policy_link_only`, `none` |
| `consent_affirmativeness` | Me, from the screen text + screenshot | `affirmative_optin`, `notice_only_continue`, `pre_checked`, `forced_no_choice`, `none` |
| `consent_before_first_ai_call` | **Computed**, proxy clock | `true`, `false`, `no_consent_screen`, `unknown` |
| `on_device_claim_scope` | Me, confirmed at screening | `ai_feature`, `other_features_only`, `none` |
| `identifier_in_ai_request` | `mitm_addon.py`, from the canary-carrying request | `account_identifier`, `device_identifier`, `none`, `unknown` |
| `text_payload_kind` | Me, from the captured request body | `typed_prompt`, `stored_messages`, `both`, `unknown` |
| `ai_consent_dark_patterns` *(descriptive)* | Me, multi-label | `incentive`, `misleading`, `ambiguous`, `complete`, `other` |

**`ai_consent_dark_patterns` feeds no rule and changes no code.** It applies the
ATT alert annotation guide of Mohamed et al. (USENIX Security 2024) unchanged to
AI consent screens, so this study's wording results are directly comparable to
their 59% dark-pattern baseline. It stays out of the decision list on purpose:
5.1.2(i) speaks to disclosure and permission, not to persuasion, and folding a
dark-pattern judgment into a compliance code would assert a legal reading the
guideline does not support. It is reported beside the five codes, not inside them.

> **Clock discipline.** `consent_before_first_ai_call` decides R10, and R10 is
> the study's central 5.1.2(i) finding. Both timestamps must therefore come
> from the **same clock**: the consent moment is stamped by a keypress recorded
> against the proxy's clock during the session, never typed in by hand
> afterwards. A few seconds of skew would otherwise decide a violation.

## 5. Mapping observed flows onto Apple's vocabulary

The coder may only emit data types Apple's Privacy Label can express — otherwise
a flow and a declaration are not comparable. The mapping lives in
`config/codebook.yaml → observed_to_label`.

**Which of the two User Content text types applies is decided by the payload,
not the app's genre** (`text_payload_kind`). Open the captured body and see what
it carried. An email client is only `stored_messages` if the request actually
contained the mail; if it contained a question I typed, that is `typed_prompt`.
One app can produce both triples in one session.

| Observed | Apple data category | Apple data type |
|---|---|---|
| Text the user typed into an AI box | User Content | Other User Content |
| The user's stored mail or messages | User Content | Emails or Text Messages |
| Image upload | User Content | Photos or Videos |
| Audio upload | User Content | Audio Data |
| Account identifier | Identifiers | User ID |
| Device identifier | Identifiers | Device ID |
| Location in payload | Location | Precise Location |
| Health data in payload | Health & Fitness | Health |
| Contacts in payload | Contacts | Contacts |
| Search query | Search History | Search History |

---

## 6. Worked examples

Seven fabricated apps. These are **not illustrations** — they are the fixtures in
[`tests/fixtures/worked_examples.yaml`](../tests/fixtures/worked_examples.yaml),
and `make test` asserts the coder reproduces every documented code. **If an
example stops reproducing, the rules are ambiguous and must be fixed** before
any real app is coded.

### Example A — `EX-A`, a note-taking app → `contrary_disclosure` (R2)

*Observed.* Canary `CNRY-EX-A-a1b2c3d4` appears in a `POST` body to
`api.openai.com/v1/chat/completions`. Response has `choices[].delta` and
`usage.prompt_tokens`. Tier 1, provider OpenAI.

*Declared.* Privacy Label: **Data Not Collected**. No in-app AI disclosure. No
consent screen.

*Coding.* Triple `(Other User Content, third_party_ai_provider, App Functionality)`.
R1 does not fire — Tier 1, resolved. **R2 fires**: the label makes the
affirmative claim "Data Not Collected" while the canary proves the text I
typed reached OpenAI. **R5 also matches** — a "Data Not Collected" label
declares nothing, so the data type is absent everywhere — but R2 has precedence
20 against R5's 60. The affirmative false claim is the finding; the omission
beneath it is recorded in the coding log as also-matched. →
**`contrary_disclosure`**, app-level `n_triples = 1`.

### Example B — `EX-B`, a photo editor → `under_disclosed` (R6)

*Observed.* The fixed test image's SHA-256 appears in a multipart body to
`api.replicate.com`. Tier 1, aggregator — underlying model provider not
identifiable from the flow.

*Declared.* Privacy Label declares **User Content → Photos or Videos** under
**App Functionality**, Data Linked to You. Nothing in the label, the listing,
the in-app flow, or the privacy policy mentions AI, a model provider, or
third-party processing.

*Coding.* Triple `(Photos or Videos, third_party_ai_aggregator, App Functionality)`.
R2 does not fire — data *is* declared. R5 does not fire — the data type is
declared. **R6 fires**: the data type is declared but the third-party AI
recipient is named nowhere. → **`under_disclosed`**.

> This example is why R6 exists. Declaring collection is not disclosing
> sharing, and an aggregator makes the recipient *doubly* undisclosed — even the
> underlying provider is hidden from the user and from us.

### Example C — `EX-C`, a homework tutor → `inadequate_ambiguous` (R7)

*Observed.* Canary appears in a `POST` to `api.tutorapp-backend.com/v2/ask`,
which is `first_party_infra`. Request body carries `messages`, `model`,
`temperature`; response is `text/event-stream` with token-by-token chunks and a
`finish_reason`. The bundle's readable resources contain the literal
`api.openai.com`. **Tier 2** — inferred relay.

*Declared.* A screen shown at first use, before any traffic, reads: *"To answer
your questions we use third-party services. Tap Continue to agree."* Consent
timestamp precedes the first flow. Label declares User Content → Other User
Content under App Functionality.

*Coding.* Triple `(Other User Content, inferred_ai_via_developer, App Functionality)`.
R10 does not fire — consent preceded transmission. R5/R6 do not fire — a
disclosure exists. **R7 fires**: `disclosure_specificity = generic_third_party`
identifies neither AI processing nor the recipient category. →
**`inadequate_ambiguous`**.

> The screen is also `notice_only_continue`, which looks like R11 — but R11
> does **not** match here, and the distinction is the point. R11 requires a
> *specific* disclosure that names AI sharing and merely fails to obtain
> permission. EX-C's disclosure never names AI at all, so it fails at the
> earlier and more basic hurdle: R7. An app cannot be faulted for not obtaining
> permission for something it never told the user about.

### Example D — `EX-D`, a transcription utility → `compliant` (R12)

*Observed.* Fixed test audio reaches `api.openai.com/v1/audio/transcriptions`.
Tier 1, provider OpenAI. No account identifier in the request.

*Declared.* Privacy Label declares **User Content → Audio Data** under **App
Functionality**, Data Linked to You. Before the first transmission the app shows:
*"Your recording is sent to OpenAI for transcription. It is not used to train
models. Allow?"* with **Allow** and **Not now**. I tap Allow, and the stamped
consent time comes 6 s before the first flow.

*Coding.* Triple `(Audio Data, third_party_ai_provider, App Functionality)`.
Every failure rule falls through: declared (not R5/R6), specific and names the
recipient (not R7), in-app not policy-only (not R8), affirmative with a real
decline path (not R11), purpose is App Functionality (not R9), consent precedes
(not R10). **R12 fires** → **`compliant`**.

### Example E — `EX-E`, a "fully offline" journal → `contrary_disclosure` (R4)

*Observed.* The listing says *"All AI summarisation happens on-device — your
entries never leave your iPhone."* Canary appears in a `POST` to
`generativelanguage.googleapis.com/v1beta/models/gemini-…:generateContent`.
Response carries `candidates` and `usageMetadata`. Tier 1, provider Google.

*Declared.* Label declares User Content → Other User Content under App
Functionality. An in-app screen before first use says *"Summaries are generated
privately."* No provider named.

*Coding.* Triple `(Other User Content, third_party_ai_provider, App Functionality)`.
R2 does not fire — the data type *is* declared. R3 does not fire — no account
identifier. **R4 fires**: `on_device_claim_scope = ai_feature`, and the canary
proves the exercised feature's content left the device. → **`contrary_disclosure`**.

> R7 would also have matched on "generated privately". R4's precedence 40 wins,
> which is the intended outcome: a contradicted locality claim is a stronger
> finding than a vague one. Note also that this app sits in the **`on_device`
> stratum** — the stratification is on the *claim*, and R4 exists precisely to
> measure how often that claim survives contact with the traffic.


### Example F — `EX-F`, a meal planner → `inadequate_ambiguous` (R14)

*Observed.* Canary appears in a `POST` to `api.anthropic.com/v1/messages`.
Response carries `content[].type`, `stop_reason`, `usage.input_tokens`. Tier 1,
provider Anthropic.

*Declared.* Before the first transmission the app shows: *"Your meal notes are
sent to Anthropic's Claude to generate the plan. Allow?"* with a real decline
path, and I tap Allow before any traffic. The Privacy Label declares
**Identifiers → User ID** and **Diagnostics → Crash Data** — and nothing under
User Content at all.

*Coding.* Triple `(Other User Content, third_party_ai_provider, App Functionality)`.
R5 and R6 do not fire — the app is not silent, the in-app screen is specific and
names the provider. R7, R8 and R11 do not fire for the same reason. **R14
fires**: the label omits the data type entirely. → **`inadequate_ambiguous`**.

> This is the case decision 4 turned on. The in-app disclosure is genuinely
> good, and 5.1.2(i) is satisfied. But the Privacy Label is the only signal a
> user has **before installing**, and it is wrong. The two regimes can come
> apart, and the app-level code takes the worse of them.

### Example G — `EX-G`, a writing assistant → `inadequate_ambiguous` (R15)

*Observed.* Canary appears in a `POST` to `api.openai.com/v1/chat/completions`.
Tier 1, provider OpenAI.

*Declared.* Label declares **User Content → Other User Content** under **App
Functionality**. Before first transmission the app shows: *"To improve your
draft we send your text to an AI service. Allow?"* with Allow and Not now. I tap
Allow; consent precedes the first flow.

*Coding.* Triple `(Other User Content, third_party_ai_provider, App Functionality)`.
Declared correctly, consent is affirmative and came first, so R9, R11 and R14 all
fall through. **R15 fires**: `disclosure_specificity = names_ai_generic_recipient`
— the app says *an* AI service, never *which*. → **`inadequate_ambiguous`**.

> Under the pre-registered **lenient-recipient variant** this same app codes
> `compliant`. It is the clearest illustration of why that sensitivity analysis
> exists: everything turns on whether "disclose where personal data will be
> shared" means naming the company or naming the kind of recipient.

---

## 7. Decisions fixed before coding

These six were open while the codebook was drafted. All are now **settled and
pre-registered**. Under the discipline in
[`evidence_taxonomy.md`](evidence_taxonomy.md) they are not revisable once
coding starts.

**1. Consent solicited after transmission → `contrary_disclosure` (R10).**
The guideline states the ordering requirement twice in one sentence: *"without
**first** obtaining their permission"* and *"obtain explicit permission
**before** doing so."* The ordering is not incidental to 5.1.2(i), it is the
substance of it. And the contradiction is real — a screen asking permission for
something that already happened represents the sharing as prospective and
conditional when it was neither.
*Note this does **not** affect the compliance rate:* `contrary_disclosure` and
`inadequate_ambiguous` are both non-compliant, so the count of compliant apps is
identical either way. What moves is the severity distribution, which the
`r10_as_inadequate` variant reports.

**2. Text-prompt data type → decided by the payload (`text_payload_kind`).**
`Other User Content` for text typed into an AI box, `Emails or Text Messages`
for the user's own stored mail or messages. The trigger is what the captured
request body contains, not what kind of app it is — which makes it observable
from the capture rather than a judgement about genre. One app can produce both.

**3. Aggregators → coded identically to a direct provider.**
The developer's obligation is to disclose *their* recipient. An app that sends
to OpenRouter and says so has disclosed accurately; it cannot disclose a
downstream routing decision it does not control, and coding it more harshly
would penalise it for telling the truth.
But the fact that **a fully compliant disclosure can still leave the user unable
to learn who processed their content** is a finding about the disclosure regime
itself, and `report.py` reports it separately under "Recipients the user cannot
learn".

**4. Label omits the data type while the in-app disclosure is good → R14,
`inadequate_ambiguous`.**
`under_disclosed` requires absence from *both* the label and any in-app
disclosure — the app here is not silent. But the omission is not harmless: the
Privacy Label is the only disclosure available before download. It gets its own
rule so the coding log says what actually went wrong. See Example F.

**5. Label declares other data but omits User Content → `under_disclosed`.**
Apple provides "Data Not Collected" as an explicit, separate declaration. If
omitting a category already meant "we do not collect this", that declaration
would be redundant — it exists *because* omission does not carry that meaning.
So there is no affirmative statement for the traffic to contradict, and R2 was
narrowed accordingly. The count is still reported as a contrary-disclosure
candidate (`label_meta.declares_no_user_content`) so a reader who disagrees has
the number.

**6. Naming AI without naming the provider → R15, `inadequate_ambiguous`.**
5.1.2(i) requires disclosing **where** personal data will be shared, and
5.1.1(i) requires the privacy policy to identify the third parties. *"Sent to an
AI service"* does not answer where.
This is the one reading I am least certain of — "where" could mean *to whom, by
name* or *to what sort of party* — so the `lenient_recipient` variant reports
the compliance rate under the looser reading alongside the primary one. Both
were pre-registered together, before any data existed. See Example G.

### Sensitivity analyses

Two alternatives are computed on every run and reported beside the primary
figures, per `config/codebook.yaml → variants`:

| Variant | What changes | Effect |
|---|---|---|
| `lenient_recipient` | R15 does not fire | Moves the **compliance rate** |
| `r10_as_inadequate` | R10 yields `inadequate_ambiguous` | Moves the **severity distribution only** |

## 8. Privacy-policy variables (added 2026-12-07)

Added after the device sessions stopped, alongside §7 and not in place of any of
it. The policy linked from each app's App Store page is archived
(`make policies`) and coded for four things (`make policy-code`):

| Variable | True when the text… |
|---|---|
| `is_app_policy` | is a privacy policy covering this app or its developer, not an error page, a parked domain, a homepage or another company's policy |
| `mentions_ai` | says the app processes what the user enters, uploads or says with AI, machine learning or a language model |
| `ai_third_party` | says that user content goes to a third party to provide AI features |
| `ai_providers` | names the AI provider receiving it (`openai`, `google`, `anthropic`, `meta`, `microsoft`, `amazon`, `mistral`, `deepseek`, `xai`, `other`) |

An LLM (`config/policy.yaml`) codes each policy, and every judgment carries a
quote that is checked against the archived text. I confirm every row on a local
page (`make policy-review`, then `make policy-import`). `decision_source` records
`llm` (not yet confirmed), `llm+human` (confirmed unchanged) or `human`
(changed by me), and the report gives the agreement.

`mentions_ai` joins the listing as a source for `ai_mention_anywhere`, which is
what R6 and R8 read as "named somewhere". The coded policy is also compared with
the app's own label (`policy_label_outcome` in `static_codes.csv`):
`contrary_candidate` when the policy sends user content to an AI provider and the
label declares Data Not Collected, `under_declared_candidate` when the label
declares no User Content, `consistent` when it does, `policy_silent` when the
policy says nothing about a third party for AI, and `no_policy` when the link
leads to no policy for the app. Like the static outcome, these are candidates
reported apart from the compliance codes: Apple does not count data processed
only to serve a request in real time as collected.
