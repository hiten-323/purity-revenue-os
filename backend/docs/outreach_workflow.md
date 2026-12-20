# Outreach workflow (single source of truth)

Goal: **at least one verified paid B2B conversion every day**, without breaking
phone, email or compliance rules. The loop below runs continuously; every stage
has a kill switch and a proof line in the logs.

## 1. Daily rhythm (IST)

| Time | What runs | Where |
|---|---|---|
| 08:00 Mon–Sat | lead enrichment (30 leads) | `scripts/enrich_high_intent.py` |
| 09:00 Mon–Sat | **daily target plan** (funnel math + close list) | `scripts/daily_target_plan.py` |
| 09:10–19:00 | AI call cycles (ticks of 120–300 s) | `worker.py` → `ai_call_cycle.run_cycle` |
| every 10 min | warm follow-up + sequence drafts + send queue | `worker.py` (`AUTO_OUTREACH_ENABLED`) |
| every 10 min | WhatsApp pacer | `scripts/whatsapp_pacer_tick.py` |
| hourly :07 | call policy snapshot (learning delta) | `scripts/call_learning_snapshot.py` |
| 19:30 | daily conversion audit | `run_daily_conversion_report.sh` |

## 2. Call loop (dial → listen → learn → adapt)

1. **Queue**: `ai_call_cycle.select_call_candidates` (cold leads + retries,
   callback windows first, priority segment, buying intent). Gates: window
   10:00–19:00 Mon–Sat, DNC/suppression, relevance, ≤1/30d and ≤2 lifetime,
   vol caps in `config/outbound_limits.json`.
2. **Dial**: `trigger-livekit-call.js` → `dispatch_guard.js` (TRAI gate).
3. **Talk**: `livekit-agent.js` streams per-turn STT; recording on
   (`CALL_RECORDING_ENABLED=true`, `/opt/purity-revenue-os/recordings`).
4. **Capture**: `founder_router /ai-call-status` → `call_intelligence.capture
   .finalize_call` classifies the outcome, mines the transcript
   (`listening.mine`: signals, refusals, quotes, DNC), merges lessons.
5. **Learn**: `variants.py` bandit (Wilson LB per opener/segment),
   `call_learning_snapshot.py` writes `CALL_POLICY_SNAPSHOT`.
6. **Adapt**: next `build_call_brief` carries `prior_view.lessons` and the
   line *"They asked about … last call — open with that."*
7. **Follow up**: `set_followup_after_call` sets `next_followup_date`;
   `warm_followup.on_call_outcome` drafts the next-step email/WhatsApp and a
   founder task for callbacks.

## 3. Conversion loop (interest → paid)

- Positive outcome (`INTERESTED`, `CATALOGUE_REQUESTED`, `SAMPLE_REQUESTED`,
  `CALLBACK_REQUESTED`) ⇒ agreement exists, so it is **warm**, not cold.
   Reproposing a warm lead is allowed (`warm_refusal`).
- `warm_followup` drafts (never sends) → `auto_send` approves only inside its
  limits (`OUTREACH_AUTO_SEND=1`, wording gates, daily caps) → `send_queue`
  drains with one approval per message.
- Nudges at +3/+7 days, parked after the 2nd, re-opened after 30.
- Callbacks become founder tasks; unpaid quotes stay in the close list.

## 4. Volume ceilings (only `config/outbound_limits.json` sets them)

| Knob | Value | Meaning |
|---|---|---|
| `AI_CALL_CYCLE_MAX_DIALS` | 6 | per cycle |
| `AI_CALL_MAX_INFLIGHT` | 3 | CALLING rows younger than 15 min |
| `AI_CALL_GAP_MIN/MAX_SECONDS` | 120/300 | spacing between dials |
| `EMAIL_DAILY_CAP` / hard max | 20 / 25 | prospect emails per IST day |
| `WA_MAX_PER_HOUR` / `WA_DAILY_CAP` | 6 / 25 | pacer |

## 5. Target math

`daily_target_plan.py` turns the last 7 days into the number of dials today
needs. With connect 20.7% and interest 11.1% of connects (≈2.3% per dial) and an
assumed 20% interest→order close, one paid order needs **~220 dials** — more than
one day of cold dialling. Therefore the plan prioritises, in order:

1. callbacks already promised (highest close rate),
2. catalogue/price/sample follow-ups on warm leads,
3. cold dialling with the bandit-chosen opener,
4. email/WhatsApp on clean leads inside caps.

## 6. What is *not* claimed

- A dial, an opt-in, a catalogue send or a quotation is **not** a conversion.
  Only `B2BPayment` (founder-verified) or a paid, non-cancelled, non-test
  Shopify order counts (`daily_target_controller`).
- The 20% interest→order figure is a planning assumption, replaced by measured
  data once the first orders exist.

## 7. Kill switches

| Switch | Off value | Stops |
|---|---|---|
| `AUTO_AI_CALLING_ENABLED` | `0` | all AI dialling |
| `AI_CALL_COLD_ENABLED` | `0` | cold cohort dials |
| `TRAI_ALLOW_MOBILE_CLI_COLD` | `0` | dialling from the mobile CLI |
| `AUTO_OUTREACH_ENABLED` | `0` | follow-ups, sequences, send drain |
| `OUTREACH_AUTO_SEND` | `0` | automation-written approvals |
| `EMAIL_SENDING_ENABLED` | `0` | email provider |

Reload after any env change:
`pm2 startOrReload ecosystem.config.js --only purity-api,purity-worker --update-env && pm2 save`

## WhatsApp delivery failures (13 Nov 2026)

`WHATSAPP_PROVIDER=klaviyo` is correct and consent is valid; a failure is almost
always Meta's, not ours.

- **Meta 131049** ("message failed to be delivered ... healthy ecosystem
  engagement") is a per-recipient marketing throttle. No code change makes it
  deliver: the mitigation is a warmer number (prospect messages us first, 24h
  service window), or another channel. Email remains the fallback.
- **`BLOCKED_NO_PROVIDER_EVENT`** means no webhook came back in 24h. It is a
  provider fact, not a consent fact, so it now **expires after
  `WA_BLOCK_COOLDOWN_HOURS` (default 72)** instead of blocking a lead forever.
  `BLOCKED_PROVIDER_CONSENT` and `BLOCKED_DNC` stay permanent.
- **`WHATSAPP_FAILED`** is no longer terminal: it may go back to
  `TEMPLATE_QUEUED` / `WHATSAPP_OPTED_IN` / `WHATSAPP_SENT`, keep the suppression
  exits, and still cannot reach a send without passing the gates.
- **Consent ordering bug (fixed)**: `later_unbound_consent` returned True on the
  first UNBOUND after any earlier consent, so a re-recorded consent could never
  clear it. It now compares the *latest* RECORDED against the *latest* UNBOUND.
- `scripts/whatsapp_unblock_stale.py` (cron 09:12 Mon–Sat) moves stale
  `WHATSAPP_FAILED` leads back to `WHATSAPP_OPTED_IN`; it never sends.
- Always log the distinction: queued-to-Klaviyo is **not** delivered. Only a
  provider webhook (`WHATSAPP_SENT` / `WHATSAPP_FAILED`) settles it.
