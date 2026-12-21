# Cold first-touch copy — v3 (13 Nov 2026)

## Why v1 was retired

v1 (`introduction`) had 241 sends and **0 conversions**. It opened with
"I hope you are doing well", described the company, and closed by asking
permission to "review our range". No price, no margin, no reason to reply.

## v3 variants (deterministic A/B on lead id: 97 A / 112 B)

- **A — margin-led.** `<company>: instant coffee at Rs 4.20 a cup`.
- **B — question-led.** `<company>: what is your current coffee rate?`

Both carry: one number (Rs 4.20 a cup, ~78% cup margin), the second-brand frame
(never a replacement), credentials (FSSAI, MSME, **GST invoice**), and one
one-line ask.

Changes from v2: the Starter Carton (Rs 1,999) offer is **removed** (Hiten,
13 Nov: not to be used in cold copy), and a GST invoice is stated because GST is
available — Hiten confirmed it. No price other than the per-cup cost is quoted,
so nothing needs to be re-priced when the trade card changes.

## Gate change that made this possible

`wording_gate._GST_RX` previously blocked any GST mention (from the 4 Nov audit
of 48 emails carrying unbacked GST wording). It now blocks only claims that are
false — "GST free", "no GST", "GST exempt", "without GST" — and allows
"GST invoice" / "with GST". Verified both ways before the rewrite.

## Gate compliance

No "100%", no sample/tasting wording, no "test/trial order", no false GST claim,
no replace/switch framing, "no chicory" never adjacent to Ultra Blend or the
Variety Box, freeze-dried claimed only where true.

## How to read the test

Drafts carry `| copy:v3A` or `| copy:v3B` in `email_drafts.reason`:

    select case when reason like '%copy:v3A%' then 'A'
                when reason like '%copy:v3B%' then 'B' else 'v1' end variant,
           count(*) sends
    from email_drafts where status in ('SENT','AUTO_APPROVED') group by 1;

Decision rule: after ~40 sends per variant keep the higher reply rate; a tie
means the offer, not the wording, is the constraint.

## Known constraint (not copy)

Most cold drafts are held by `email_repeat_guard` for a domain already emailed in
the last window, and the daily cap is 20, so the queue drains over days. Cold
email has never produced a paid order; calls and warm replies stay the
conversion path.


## v4 — B's ask was itself a blocker (Hiten, 13 Nov)

v3B asked "who supplies your instant coffee today, and at what rate?". That makes
the price of a reply a confidential commercial disclosure to a stranger — no
buyer does it, so the copy was unanswerable regardless of the offer.

v4B removes the disclosure instead of softening it:

    Reply "rate" and I will send our trade rate card. Compare it with what you
    pay today — you do not need to share your current price with us.

The ask is now one word and costs the reader nothing. A stays v3A (margin-led,
same one-word ask). Current open cold drafts: 97 v3A / 112 v4B, zero remaining
drafts that ask for a supplier rate.

Lesson recorded for every future follow-up: never make a prospect disclose
price, volume or supplier to get our information. Ask for one word, give the
number, let them compare privately.


## v5 — positioning (Hiten, 13 Nov)

> "We will act as a secondary coffee brand or a fallback brand with earning
> opportunity upto 30%"

The proposition is now two things, and both speak to the buyer's pocket:

1. **Second / fallback brand** — the honest reason a buyer keeps a second
   supplier: continuity when the primary is short, late or raises rates. This is
   also what the gates require ("never replacing their supplier").
2. **Up to 30% margin** on our trade rate, with the coffee landing near
   Rs 4.20 a cup to serve.

"Up to 30%" replaces the earlier "78% cup margin", which described the cafe's
selling price rather than what the buyer earns. Hedged as "up to" because it
depends on SKU and quantity; never quoted as a flat guarantee.

- A: `<company>: a second coffee brand, up to 30% margin`
- B: `<company>: fallback coffee brand, up to 30% margin` (still the one-word
  "rate" ask, still no disclosure of their current price)

Open cold drafts at switch: 97 v5A / 112 v5B, all 209 carrying fallback framing
and the 30% line, zero drafts using replace/switch language.

### Open business rule to confirm

Repo pricing policy has B2B at 25% off list. "Up to 30%" is a wider discount, so
either the trade card now goes to 30% for qualifying volumes, or the copy should
cap at 25% until the card changes. Not changed in code — needs Hiten's number.


## v6 — the 30% is 25% trade + 5% cash (Hiten, 13 Nov)

The composition is now stated instead of implied:

> You get 25% trade discount on list, plus 5% cash discount on advance payment
> — up to 30% margin for you. The coffee lands near Rs 4.20 a cup to serve.

Why this is stronger than a flat "30%": it survives arithmetic, it matches the
standing 25% B2B rule, and the last 5% is earned by paying early rather than
given away on every order. "Up to" is honest — the 30% only exists on advance
payment.

Open cold drafts at switch: 97 v6A / 112 v6B, all 209 stating both components.

Already implemented, so the copy is not inventing a number: `quotation_sample_engine.py` applies
`DISTRIBUTOR_TRADE_DISCOUNT` (25%) plus `DISTRIBUTOR_CASH_DISCOUNT` (5%) when payment terms are
ADVANCE/COD, and `warm_followup.py:225` and `outreach_orchestrator.py:622` already say
"30% margin (25% trade discount + 5% cash discount)" on the other channels. Cold email now
matches calls and follow-ups instead of contradicting them.
