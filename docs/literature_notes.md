# Literature notes — what this study adapts from three sources

Method notes, not a literature review. Each section records **what I am taking**,
**what I am changing**, and **what the paper's numbers let me predict** about my
own pipeline. All figures below were read from the papers' own text, not from
memory; page-level citations should be added before these notes go into the
final report.

---

## 1. Lalaine — flow-to-label consistency

> Xiao, Li, Qin, Bai, Guan, Liao, Xing. *Lalaine: Measuring and Characterizing
> Non-Compliance of Apple Privacy Labels.* USENIX Security 2023.
> Indiana University Bloomington / Orion Security Lab, Alibaba Group.

### What it did

First systematic study of **data-flow to privacy-label ("flow-to-label")
consistency**. Ran 6,332 iOS apps; **5,102 fully tested**; found **3,423 apps
with non-compliant labels**.

Their three inconsistency types, defined formally over the label's *purpose*
dimension:

| Type | Definition | Apps |
|---|---|---|
| **Neglect Disclosure** | No flow-relevant label statement exists at all (`S_f = ∅`) — data collected but not disclosed | **3,281** |
| **Contrary Disclosure** | A relevant label exists, the flow's purpose is absent from it, and the label declares a purpose the flow does not have | **1,628** |
| **Inadequate Disclosure** | A relevant label exists and correctly declares *some* purposes, but not all of the flow's purposes (proper subset) | **677** |

### What I adapt

**The consistency model itself** — comparing an observed flow against a
declaration, coded per data object rather than per app, then rolled up. My five
codes are recognisably descended from their three, and the shared names are
deliberate so the results are comparable.

**Apple's four-layer label structure**, which they state precisely: *four data
usages, six purposes, 14 data types, 32 data items*. My `src/audit/schemas.py`
encodes exactly 4 / 6 / 14 / 32 — an independent confirmation that the
vocabulary is complete.

### What I change, and why

| Lalaine | This study |
|---|---|
| **Frida on jailbroken devices + Fiddler** | **mitmproxy + trusted root CA, stock device.** Their method is explicitly out of scope for me. Mine must be something Apple or a regulator could run at scale. |
| Inconsistency defined over **purposes** | Defined over **recipient** as well. 5.1.2(i) is about *sharing with a third-party AI provider*, a dimension the label expresses only weakly. My R6 has no Lalaine analogue. |
| Severity: **Neglect > Contrary > Inadequate** | Severity: **Contrary > Under-disclosed > Inadequate**. |
| 5,102 apps, automated | 60 apps, hand-exercised |

> **The severity inversion is a deliberate, documented divergence.** Lalaine
> ranks Neglect (my `under_disclosed`) *above* Contrary. I rank Contrary above,
> because in my setting a "Data Not Collected" declaration or an on-device claim
> is an affirmative representation a consumer can rely on and act against,
> whereas silence merely fails to inform. This is a judgment about consumer harm
> under a disclosure rule, not a correction of their work — and it must be
> **stated in the methods section**, because a reader who knows Lalaine will
> otherwise assume I inherited their ranking.

### What their numbers predict for me

**1,230 of 6,332 apps (19.4%) could not be fully analysed** — certificate
pinning defeating Fiddler, anti-Frida measures, and jailbreak detection. That is
the closest published analogue to my **Tier 3 rate**, and it is a *floor*, not
an estimate: two of their three failure causes (anti-Frida, jailbreak
detection) do not apply to me, but they also *had* instrumentation I have
renounced. Against my pre-registered 30% threshold for switching to a bounded
headline, ~19% is uncomfortably close.

---

## 2. ATTention Please! — classifying the permission prompt itself

> Mohamed, Arunasalam, Farrukh, Tong, Bianchi, Celik. *ATTention Please! An
> Investigation of the App Tracking Transparency Permission.* USENIX Security
> 2024. Purdue / UC Irvine. Code: `purseclab/ATT_Analysis`.

### What it did

Derived four violation patterns from **Apple's own ATT alert guidelines**
(G1–G4), built **ATTCLS** (contrastive learning for language modelling + a
fully connected net, multi-label), applied it to **4,000 iOS apps**, and found
**59% of alerts use dark patterns**. Followed with a 114-participant user study.

Their labels, from the annotation guide built on 250 randomly sampled alerts:

| Label | Meaning | Example |
|---|---|---|
| **Incentive** | Promises a reward, coupon, offer, or free access for granting | *"We can offer our service for free to you only by delivering personalized ads."* |
| **Misleading** | Promises better content, experience, or fewer ads | *"…offer more relevant content and provide you with a better experience."* |
| **Ambiguous** | Technical or vague terms a standard user cannot parse | *"App would like to access IDFA for tracking purpose."* |
| **Complete** | States the purpose and how data will be used | *"This helps [app] and our ad partners provide you with a more personalized ad experience."* |
| **Other** | None of the above, yet still does not express the purpose | *"Your data allows for the optimization of the in-app ad experience."* |

Purpose-string distribution: Misleading 36.8% of unique alerts, Ambiguous 8.6%,
Incentive 6.8%. Labels are **multi-label** — one alert can be both Incentive and
Misleading.

### What I adapt

**The idea that the prompt text is itself the measurement object**, classified
against the platform's own stated guidelines. That is precisely what 5.1.2(i)
invites: it mandates disclosure and permission but does not prescribe wording,
so the wording is where compliance actually lives.

I am transplanting their label set from **ATT alerts to AI consent screens**,
which is the novel move. `config/codebook.yaml → disclosure_specificity` maps
onto theirs:

| Mine | Theirs |
|---|---|
| `names_ai_and_recipient` | ≈ Complete |
| `names_ai_generic_recipient` | between Complete and Ambiguous |
| `generic_third_party` | ≈ Ambiguous |
| `policy_link_only`, `none` | no analogue — ATT alerts always exist; AI disclosures often do not |

**Their Incentive and Misleading have no analogue in my codebook, and should.**
An AI consent screen reading *"Allow AI to give you smarter results"* is exactly
their Misleading pattern relocated to a new permission. I am therefore adding a
separate multi-label variable, `ai_consent_dark_patterns`, using their five
labels unchanged, so my results are directly comparable to their 59% baseline.
It does not feed the five compliance codes — it is a parallel descriptive
result.

### What I change

They classify **automatically at scale** (4,000 apps, an ML classifier with
reported per-label F1). I classify **by hand at n = 60** with a written
labelling guide, and I record an intracoder agreement rate via the blind
`recode` pass. At my n, a trained classifier would be more overhead than
signal — but their labelling guide is the right starting point, and using it
unchanged is what makes the comparison legitimate.

**Note on scope.** ATT and 5.1.2(i) are different regimes. Under Apple's own
definition, sending a prompt to an AI provider is a *service-provider*
relationship, not tracking, so ATT does not attach to it. My study records the
ATT prompt for apps that also contact `ad_attribution_broker` hosts, and keeps
the two questions separate.

---

## 3. Gao et al. — the frame-building baseline

> Gao, Wang, Liu, Liu, Yang, Zhang. *Mind your key: An Empirical Study of LLM
> API Credential Leakage in iOS Apps.* arXiv:2606.12212, 10 June 2026.

### What it did

Built **LLMKeyLens** to detect leaked LLM API credentials in iOS apps. Of 444
apps, **282 exposed exploitable credentials** across ≥10 providers, in three
patterns (JWT-based 48%, unauthenticated backend proxy 33%, plaintext key 19%).
Three months after disclosure, only 28% had remediated.

### ⚠️ Correction to the brief's premise

The brief describes their pipeline as *"5,600 AI-related listings → 444
confirmed LLM apps."* **The actual funnel has a sampling stage in the middle:**

```
keyword crawl of the US App Store via the iTunes Search API   (Oct 2025)
  └─ dedupe on trackId AND bundleId          -> 5,619 unique apps  [25 Oct 2025]
      └─ STRATIFIED RANDOM SAMPLE            -> 1,092 apps
         (99% confidence, ±3.5% margin of error; sampled because manual
          validation by 6 paid annotators was the binding cost constraint)
          └─ manual validation, 3 pairs cross-validating 364 each
             - 45  excluded: download failure
             - 63  excluded: install/launch failure
             - 318 excluded: accessibility (paywalled AI, invite codes,
                             geo-restriction, or user-supplied API keys)
             - 222 excluded: no observable LLM functionality (5-min protocol)
             - disagreements in 46/1,092 (4%), resolved by a third evaluator
              -> 444 apps with confirmed, exercisable LLM features
```

So 5,619 → 1,092 → 444. The "5,600" is the **deduped frame**, not the direct
input to 444. Worth correcting in the progress report, because the 1,092 stage
is the part I am actually copying.

### What I adapt

**The funnel shape, and its justification.** They sample *before* manual
screening precisely because hand-validation is the expensive step — the same
constraint I have, with one person instead of six. My frame ≥ 250 → screen →
sample 60 is the same architecture at one-tenth the scale.

**Their exclusion criteria map almost one-to-one onto mine** (X1–X9 in
`protocol/inclusion_criteria.md`), and their category (3)(c) surfaced one I had
missed: **apps requiring the user to supply their own API key**. Those are out of
scope for me too — if the user pastes their own OpenAI key, the developer is not
the one sharing data with a third-party AI provider, and 5.1.2(i) does not
attach in the same way. Added as **X10**.

**Their interception design is my design**, and it is the strongest available
precedent that my constraints are workable: *"mitmproxy … installing a custom
root certificate, **avoiding jailbreaking and binary decryption**"*, on a
physical device, with an addon recording request/response pairs containing a
**predefined test prompt**. That test prompt is my canary. They ran five
mitmproxy instances on ports 8080–8084 to parallelise; at n = 60 I do not need to.

### Two findings that changed my design

**(a) Proxy bypass is a distinct failure mode from pinning — and it is silent.**

> *"many Apps bypass the iOS system HTTP proxy via low-level networking APIs
> (e.g., `NWConnection` from Apple's Network framework) that ignore the system
> proxy settings."*

Such an app produces **no captured traffic at all** — not a TLS handshake
failure. Under my original Tier 3 criteria that would have been misread as a
*clean negative* ("interception worked, no AI traffic seen"), biasing the study
toward finding less transmission than occurs. `evidence_taxonomy.md` §4 now
treats a zero-traffic session as **proxy-bypass-suspected, not a negative**, and
the capture addon flags any session with no flows at all.

They handled it with **VPN-based transparent interception** (Potatso routing all
device traffic to mitmproxy in transparent mode). That defeats *proxy evasion*,
not *pinning* — a pinned app still rejects the certificate — so it stays inside
my constraints and is worth adopting as a fallback. They reached **427/444
(96%) captured**.

**(b) Most LLM apps relay through a developer backend, not the provider.**

Of 427 captured apps: **60** made direct calls to known provider endpoints;
**355** routed through a developer-controlled backend proxy, detected by
response shape — a `model` field matching a known model identifier, or a `usage`
object with `prompt_tokens`/`completion_tokens`.

**That is ~85% relay versus ~15% direct**, and it is the single most important
planning input in these notes: **my Tier 2 detectors, not Tier 1 fingerprint
matching, will carry the study.** A pipeline tuned for Tier 1 would resolve
roughly one app in seven. It also validates the Tier 2 signal list — their two
production signals are my groups B and D.

### What I change

They ask *"is a credential exposed?"*; I ask *"was this disclosed?"* Their
detection stops once a request is attributed to an LLM endpoint; mine starts
there and has to establish, via the canary, that **the user's own content** was
in that request — "the app talks to OpenAI" and "my prompt went to OpenAI" are
different claims, and only the second supports R2 or R4.

---

## 4. Static analysis: what FairPlay actually costs me

Gao et al. state the constraint plainly: iOS compiles to native ARM64, *"no
decompiler can fully recover readable source code"*, and static analysis
*"requires a jailbroken device to decrypt and extract the FairPlay-protected
binary from memory using tools such as frida-ios-dump or Clutch"* — both out of
scope.

So `static_scan.py` (Week 6) can read, without decryption:

- `Frameworks/*.framework` **directory names** and their `Info.plist` bundle IDs
- the app `Info.plist`
- `PrivacyInfo.xcprivacy` **privacy manifests** — these declare collected data
  types and are worth diffing against the Privacy Label directly
- plain-text resources: `GoogleService-Info.plist`, JSON/plist config

and **cannot** read strings inside the encrypted Mach-O `__TEXT` segments.

**Consequence for the methods section, stated plainly:** SDK detection by
framework name works well; **endpoint-literal detection will be weak**, because
most endpoint strings live in the binary rather than in a loose resource. Tier 2
group E is therefore a *corroborating* signal only, and the Tier 2 threshold
already requires at least one signal from the traffic itself (groups A–D). The
practical effect is small precisely because (b) above shows the traffic-side
signals are abundant.

---

## 5. Where this study is new

| | Lalaine | ATTention Please! | Gao et al. | **This study** |
|---|---|---|---|---|
| Object | Privacy Label vs. flows | ATT alert text | Leaked credentials | **AI disclosure vs. flows** |
| Rule measured | Label accuracy | ATT guidelines | — | **Guideline 5.1.2(i)** |
| Recipient dimension | weak | n/a | provider identified | **central** |
| Consent *ordering* | not measured | not measured | not measured | **the key variable** |
| Needs jailbreak | yes | no | no | **no** |
| n | 5,102 | 4,000 | 444 | 60 |

The gap all three leave open is the one 5.1.2(i) created on 13 November 2025:
**whether the app told the user, in-app and beforehand, that a third party's AI
would see their content.** Lalaine measures the label but not the recipient;
ATTention Please measures a prompt but for a different permission; Gao et al.
identify the AI flows but ask a security question about them. The contribution
here is the join — and the ordering variable, which requires a timestamped
capture alongside a timestamped consent event, and which none of the three
collect.
