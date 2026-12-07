# Exploratory captures

Three real captures from the iPad (9th generation, iPadOS 26.7.3) exist: the two
rig-check apps and the one study session run before device sessions stopped on
2026-12-07. They are observations, not ground truth. None ran the full study
script on a balanced subset, and no rate is computed from them. Each is
read from its `captures/<id>/session_summary.json` and stored bodies, which are
gitignored. The policy codings beside them are the confirmed ones in
`data/policies/policy_codes.csv`.

## APP-40 (rig check `VALIDATE-03`, 2026-11-16)

- The canary left the device raw, in a POST to `/v1/chat/completions` on a bare
  IP address that is not a known AI provider. The body was an OpenAI
  chat-completions request (`messages`, `model`, `temperature`, `stream`) naming
  `gpt-3.5-turbo-16k`, with a `user` field carrying a UUID.
- The relay answered with OpenAI's own error text: the model "has been
  deprecated", code `model_not_found`. The relay passes requests on to OpenAI, and
  the chat feature did not work on the day.
- Tier: `tier2_inferred_relay`, from 9 flows across 7 hosts.
- Label: declares Other User Content, not linked to the user. Policy:
  mentions AI and names no third party for it.

## APP-37 (rig check `VALIDATE-02`, 2026-11-16)

- The app's AI traffic goes to `api.aiproxy.pro`, a hosted proxy for AI provider
  APIs, and the app rejected the proxy's certificate there: pinning, so
  `tier3_unresolved` (T3a). The canary could not be observed. No bypass was tried.
- The 8 hosts it did reach, in 17 flows, were analytics, crash reporting, push,
  paywall and subscription services, and `huggingface.co`.
- Label: declares Audio Data, not linked to the user. Policy: no mention of AI
  and no third party for it.

## APP-29 (first study session, 2026-12-07)

- An ATT prompt and an in-app AI consent screen were shown. The consent keypress
  was stamped at 03:15:08Z. The app's speech and chat WebSockets were opened 15 s
  and 37 s after it.
- The AI feature talks over those WebSockets, and the capture did not record
  WebSocket messages until later that day. So the canary's absence (0 hits in
  216 flows) says nothing about the app.
- It was recorded `tier3_unresolved` only because one TLS handshake, to a
  live-update service (`plugin.capgo.app`), dropped as the app was closed.
- Label: declares Audio Data and Emails or Text Messages, not linked. Policy: user
  content goes to third parties for AI, naming OpenAI and one other provider.
