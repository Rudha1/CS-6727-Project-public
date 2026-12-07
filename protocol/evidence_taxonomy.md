# Evidence taxonomy and the bounds rule

**Version 1 — fixed 2026-09-20, before data collection.**

This document defines what counts as evidence that user data reached a
third-party AI provider, and — critically — commits in advance to how
unresolvable apps are reported.

---

## 1. Why tiers exist

The honest answer to "did this app send my prompt to OpenAI?" is not always yes
or no. Three situations arise, and collapsing them into two would misstate the
result:

1. We decrypted a request to a provider's own endpoint. **We know.**
2. Traffic stops at the developer's own backend, but everything about the
   request and response says an LLM is on the other side. **We can infer.**
3. The app pins its certificates, or encodes payloads opaquely, and the method
   forbids defeating either. **We cannot tell.**

The third case is not a failure of the study. Under the method's hard
constraints — no jailbreaking, no instrumentation frameworks, no pinning bypass,
no binary patching or decryption — a pinned app is a **finding about what a
scalable audit can and cannot see**, which is itself relevant to a regulator
deciding whether Guideline 5.1.2(i) is enforceable by observation.

## 2. Tier 1 — Confirmed direct

> A decrypted request from the app to a host classified `ai_inference` in
> `config/fingerprints.yaml`.

**Inclusion criteria — all must hold:**

- The flow was decrypted (TLS interception succeeded; the app did not reject
  our certificate for this host).
- The destination host matches an `ai_inference` fingerprint by longest-suffix
  wildcard match.
- The flow originated from the app under test during its session window.

**Strengthening evidence, recorded when present:**

- **Canary hit** — the session's unique `CNRY-{app_id}-{8 hex}` string appears
  in the request body. This is the difference between *"the app talks to
  OpenAI"* and *"my typed content went to OpenAI"*. Only a canary-backed flow
  can trigger R2 or R4.
- **Fixed test image SHA-256** matched raw, in multipart, or base64-encoded.
- Provider identified, and whether it is an **aggregator** (OpenRouter,
  Together, Replicate, Groq-hosted). An aggregator satisfies Tier 1 as to *a*
  third-party AI recipient, but the underlying model provider is unknowable
  from the flow and is recorded as such — it matters for the
  provider-distribution result and, separately, means the user cannot learn the
  eventual recipient either.

## 3. Tier 2 — Inferred relay

> Traffic terminates at a developer-controlled backend (`first_party_infra`),
> but converging signals identify AI processing on the other side.

**Inclusion criterion:** at least **two independent signals** from *different*
groups below, at least one of which is observed in the traffic itself.

A single signal is not enough. `model` as a JSON key could be a database model;
`text/event-stream` could be any push channel. Two signals from different
groups is the threshold this study commits to, and every Tier 2 attribution
records which signals fired.

| Group | Signals |
|---|---|
| **A. Request shape** | LLM-typical keys: `messages`, `model`, `temperature`, `max_tokens`, `stream`, `prompt`, `system`, `contents` (Gemini) |
| **B. Response shape** | OpenAI (`choices`, `delta`, `finish_reason`, `usage.prompt_tokens`); Anthropic (`content[].type == "text"`, `stop_reason`, `usage.input_tokens`); Gemini (`candidates`, `usageMetadata`) |
| **C. Streaming** | `Content-Type: text/event-stream`, or chunked token-by-token delivery |
| **D. Model names** | `gpt-`, `o1`/`o3`/`o4`, `claude-`, `gemini-`, `deepseek`, `mistral`, `llama`, `grok`, `kimi`, `moonshot`, `qwen` |
| **E. Bundle artefacts** *(static)* | Provider SDK frameworks or bundle IDs, or provider endpoint literals in readable bundle resources |
| **F. Documentary** | Named AI subprocessors in the app's privacy policy |

Groups **E** and **F** are corroborating, not sufficient: an SDK in the bundle
does not prove it was exercised, and a subprocessor list does not prove this
feature used it. **At least one Tier 2 signal must come from groups A–D** —
that is, from the traffic.

> **Known limitation on group E.** App Store binaries are FairPlay-encrypted,
> and decrypting them requires a jailbreak, which is out of scope. Framework
> *names*, framework `Info.plist` bundle IDs, the app `Info.plist`,
> `PrivacyInfo.xcprivacy` manifests, and plain-text resources are readable;
> strings inside the Mach-O `__TEXT` segments are not. Endpoint-literal
> detection is therefore much weaker than SDK-name detection. See
> [`docs/literature_notes.md`](../docs/literature_notes.md) §4.

## 4. Tier 3 — Unresolved

> Certificate pinning or opaque encoding prevented a determination.

**Inclusion criteria — any one:**

- **T3a — Certificate pinning.** The `tls_failed_client` hook recorded the app
  rejecting our certificate for the host(s) that would plausibly carry inference
  traffic, and no `ai_inference` flow was decrypted.
- **T3b — Opaque encoding.** Request bodies to candidate hosts are encrypted at
  the application layer, compressed with an unknown scheme, or use an
  undocumented binary encoding, so no Tier 2 signal from groups A–D can be
  evaluated.
- **T3c — Proxy bypass.** The app exercised its AI feature successfully, yet the
  capture recorded **no flows at all**, or flows from every part of the app
  *except* the AI feature.
- **T3d — Refuses to run.** The app will not function while a proxy is
  configured, and no alternative within the method's constraints exists.

> **T3c is easy to misread, and the misreading is dangerous.** An app can ignore
> the iOS Wi-Fi HTTP proxy entirely by using low-level networking APIs —
> `NWConnection` from Apple's Network framework, for instance — which do not
> consult system proxy settings. The result is **silence**, not a handshake
> failure: no TLS error, no flow, nothing. Gao et al. (arXiv:2606.12212) observed
> this across their corpus and named it *proxy-bypassing*.
>
> A zero-traffic session therefore **must never be recorded as a clean negative**.
> "We intercepted everything and saw no AI traffic" and "the app routed around
> our proxy" are opposite findings that look identical in the capture. Any
> session whose AI feature was exercised but which produced no flows is flagged
> `proxy_bypass_suspected` by the capture addon and enters Tier 3 unless the
> transparent-mode retest below resolves it.

**Retest before concluding T3c.** Gao et al. recovered these apps with
**VPN-based transparent interception**: all device traffic is routed to the host
via a VPN client, where mitmproxy runs in transparent mode at the network layer,
capturing regardless of the app's proxy settings. That defeats *proxy evasion*,
not *pinning* — a pinned app still rejects our certificate — so it remains
inside this study's constraints and is the required second attempt before an app
is recorded T3c. With it they reached 427/444 (96%) captured.

**Tier 3 is recorded, never worked around.** The TLS failure list, the hosts
involved, and the point in the interaction script where the app stopped are all
logged. An app is Tier 3 *for this method*, which is the claim the study makes.

## 5. Assigning a tier to an app

Tiers attach to flows; a compliance code attaches to an app. The app's tier is
the **strongest tier achieved for a flow carrying user content**:

```
tier1_confirmed_direct   if any user-content flow matched an ai_inference host
tier2_inferred_relay     else if any user-content flow met the Tier 2 threshold
tier3_unresolved         else if T3a (pinning), T3b (opaque), T3c (proxy bypass,
                              after a failed transparent-mode retest),
                              or T3d (refuses to run)
clean_negative           else -> interception demonstrably worked for this app
                              (flows were captured and decrypted), the AI feature
                              was exercised, and no AI-bound flow was observed
```

That last branch matters, and it is narrow on purpose. A clean negative requires
**positive evidence that interception worked** — decrypted flows from the app to
*something* — not merely the absence of errors. An app that produced no flows at
all has not demonstrated anything and is T3c, not a negative. Folding genuine
negatives into Tier 3 would inflate the unresolved rate for no reason; folding
proxy-bypassing apps into the negatives would understate how much data leaves
the device, which is the worse error of the two.

---

## 6. The bounds rule — pre-registration

> **This rule was fixed on 2026-09-20, before any data collection, and is not
> revisable after results are seen.**

Let, over apps with a completed interaction session:

| Symbol | Meaning |
|---|---|
| `R` | **resolved** apps — Tier 1 or Tier 2 |
| `U` | **unresolved** apps — Tier 3 |
| `C` | resolved apps whose app-level code is `compliant` |

Three figures are computed **every time**, by `report.py`, with no option to
emit one without the others:

```
primary (compliance among resolved)   =  C / R
lower bound (every Tier 3 non-compliant) =  C / (R + U)
upper bound (every Tier 3 compliant)     = (C + U) / (R + U)
unresolved rate                          =  U / (R + U)
```

**Headline selection, decided in advance:**

- If `unresolved rate ≤ 30%` — the headline is the **primary** rate, reported
  with the bounded range beside it.
- If `unresolved rate > 30%` — the **bounded range** becomes the headline
  number, and the primary rate is reported as a secondary figure.

### Why this is pre-registered

The unresolved rate is not known in advance and is plausibly large: pinning is
common in exactly the apps most likely to be interesting. Seeing the results first gives me an
obvious and entirely unconscious incentive to pick whichever presentation looks
cleaner. Fixing the rule beforehand — in version
control, with a date, before the collector existed — removes that choice.

The same discipline applies to the six coding decisions in
[`codebook.md` §7](codebook.md#7-decisions-fixed-before-coding), and to the two
sensitivity analyses declared alongside them. Both alternatives are computed on
every run, so neither can be picked once the numbers are in.

### What the bounds are not

The bounds are **not** a confidence interval. They express *measurement
uncertainty from non-interception*, not sampling error. Sampling error is
reported separately, from the stratified design and the realised `n`. A report
that gives one without the other is incomplete, and `report.py` emits both.

## 7. Controls against false positives

A fingerprint list that over-matches would inflate Tier 1. `make controls`
takes session JSONL from **5 non-AI apps** — apps with no consumer-facing AI
feature, run through the same interaction script — and reports any
`ai_inference` match. The expected result is zero. Any hit is a fingerprint bug
to fix before the main collection, and the control run is reported in the
methods section either way.
