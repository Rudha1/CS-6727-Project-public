# Pre-registered expectations

**Registered 2026-10-20. Not revisable.**

Written before the screening subsample was re-drawn, and before any LLM
screening, sampling, Privacy Label scrape, static scan or device session. The
machine-readable copy is [`config/expectations.yaml`](../config/expectations.yaml);
`report.py` prints each measured value next to its prediction and flags any
that land in the surprise band. A prediction is never printed as a result.

The point is the same as the bounds rule in
[`evidence_taxonomy.md`](evidence_taxonomy.md) §6: once the numbers exist, every
one of them will look as if it was obvious all along. Writing down what I
expected, and what would surprise me, before collection is the only way to tell
afterwards which results were actually informative.

## 1. The predictions

| Measure | Expected | Would surprise me |
| --- | --- | --- |
| Minutes per app (10-app subset) | 10–15 | over 25 |
| Tier 3 unresolved rate | 20–35% | under 10%, or over 50% |
| Static-to-observed agreement | 60–80% | under 40% |
| Apps naming a third-party AI provider on the product page | under 25% | over 50% |
| Apps declaring Data Not Collected while transmitting | 10–20% | zero |
| Sampled apps routing via an aggregator | 10–20% | over 40% |

## 2. How each is measured

| Measure | Numerator | Denominator | Source |
|---|---|---|---|
| Minutes per app | median `minutes` | device sessions | `data/sessions/session_log.csv` |
| Tier 3 rate | sessions with `tier = tier3_unresolved` | device sessions with a summary | `captures/<APP>/session_summary.json` |
| Static agreement | resolved device apps whose static prediction matches (§3) | resolved device apps | `data/groundtruth/agreement.json` |
| Names an AI provider | `label_meta.ai_mention_in_listing = true` | sampled apps with a label record | `data/labels/label_meta.csv` |
| Data Not Collected while transmitting | `declares_data_not_collected` and a canary hit to a Tier 1 or Tier 2 recipient | device sessions with a label record | label meta + session summaries |
| Aggregator | sessions with any `tier1_aggregators` | device sessions with a summary | session summaries |

**On "AI disclosure in the label".** Apple's Privacy Label vocabulary — four
sections, six purposes, 14 categories, 32 types (`src/audit/schemas.py`) — has
no item for AI processing or for a third-party AI recipient. Measured against
the label alone the rate is zero by construction, which says nothing. The
measure is therefore *naming a third-party AI provider anywhere on the product
page*, listing text or label, using `provider_mention_keywords`. A generic
"AI-powered" does not count: it describes a feature, not a recipient.

Every proportion is reported with its Wilson 95% interval and its `k / n`.

## 3. The static prediction

Defined here, before `static_scan.py` runs on any sampled app, so the
ground-truth subset tests a rule that could not be tuned to it.

**Prediction, per app:**

```
direct            any AI SDK framework or bundle id whose provider is not
                  on_device (config/fingerprints.yaml -> ai_sdks,
                  ai_sdk_bundle_ids), or any ai_inference host found as an
                  endpoint literal in a readable bundle resource
on_device_only    only on-device SDKs found, and no direct signal
no_direct_signal  anything else with a readable IPA
unavailable       no IPA, or the IPA could not be read - excluded
```

**Observed outcome, per device app:**

```
tier1_confirmed_direct          -> direct
tier2_inferred_relay            -> not direct
clean_negative                  -> not direct
tier3_unresolved                -> excluded from the denominator, counted separately
```

`on_device_only` and `no_direct_signal` both predict *not direct*. Agreement is
predicted-direct-and-observed-direct plus predicted-not-and-observed-not, over
resolved device apps.

**What "no direct signal" does and does not mean.** App Store binaries are
FairPlay-encrypted; framework names, bundle ids, `Info.plist`,
`PrivacyInfo.xcprivacy` and loose resources are readable, Mach-O strings are
not. Swift packages are statically linked by default and leave no
`.framework` directory. Most AI apps relay through their own backend. So *no
direct signal* means "no evidence of a direct provider integration", never
"does not transmit". It is not a claim that the app keeps data on the device.

## 4. Precision at n = 10

The ground-truth subset is 10 apps, fixed now. At that size the agreement
interval is wide, and that is stated here rather than discovered later:

| Agreement | Wilson 95% |
|---|---|
| 5 / 10 | 24–76% |
| 6 / 10 | 31–83% |
| 7 / 10 | 40–89% |
| 8 / 10 | 49–94% |
| 9 / 10 | 60–98% |

The expected band (60–80%) and the surprise threshold (under 40%) cannot be
told apart by a single 10-app result unless it is extreme. The agreement figure
is evidence about the static method's limits, not a licence for precise claims
about the other 30 apps.

**Selection is stratified on the prediction**, so a raw agreement rate does not
transfer to the static-only apps. `make groundtruth-report` therefore reports:

- **PPV** — share of predicted-*direct* apps observed direct, with its interval;
- **NPV** — share of predicted-*not-direct* apps observed not direct, with its
  interval;
- **reweighted agreement** — `w_direct * PPV + w_not * NPV`, where the weights
  are the shares of each prediction among the 30 static-only apps. This is the
  estimate that applies to them.

With roughly five apps per prediction, PPV and NPV each carry intervals of
about ±30 points. That is the honest precision of the method at this scale.

## 5. What happens if a prediction is wrong

Nothing, procedurally. A result in the surprise band is reported as a
surprise, with the prediction beside it. Nothing here changes a decision rule,
a threshold, or the sample.

## 6. Amendment, 2026-11-01: an exploratory trace rule

**Post hoc. Added after the static scan, before the ground-truth subset was
drawn or any device session run.**

The registered rule (§3) matched no AI SDK and no AI endpoint in any of the 40
sampled apps: every prediction is `no_direct_signal`. That result stands as the
primary static finding. It also made the planned balance between predicted-direct
and predicted-not-direct apps impossible.

An exploratory search of the apps' readable files then found provider, model and
AI-library names in a minority of apps (`openai`, `anthropic`, `gpt-4o`,
`deepseek`, the AIProxy and GPTEncoder libraries, and others). The **AI trace**
rule makes that search explicit: an app has a trace if any registered signal
fires, or a library in `config/fingerprints.yaml → ai_traces.libraries` ships in
its bundle, or a pattern in `ai_traces.patterns` appears in a readable resource.
The patterns are the ones that search used, so they were chosen knowing which
apps they would flag. That is why the rule is exploratory.

**Use.** The ground-truth subset is balanced on it: up to 5 apps with a trace
and the rest without, under the same category and centrality constraints.
`make groundtruth-report` gives agreement under the registered rule first (where
every app predicts not-direct, so it reduces to the NPV) and under the trace rule
second. A trace means the app is built around a named provider; it is not
evidence of a direct call, and the sessions are what test that.

Nothing in §1–§5 changes.
