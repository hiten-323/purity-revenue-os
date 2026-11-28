# Server fixes — 27 Nov 2026, ~11:55 PM–12:15 AM IST (Vrini, approved by Hiten 11:52 PM IST)

Scope: only the fixes Hiten approved. Nothing committed to git. nuraveda-voice / nuraveda-voice-agent untouched. No sends, no calls.

## Backups (all on this VPS)
- DB: `backend/backups/purity_beans_pre_fix_20261127.db` (sqlite .backup, integrity ok, 3,065 leads at 23:53 IST)
- Antigravity uncommitted work: `/opt/purity-revenue-os/backups/antigravity_uncommitted_20261127.patch` (git diff + untracked file list) and `/opt/purity-revenue-os/backups/code_20261127/changed_files.tgz` (131 changed/untracked files)
- Pre-edit copies of every file I edited: `/opt/purity-revenue-os/backups/code_20261127/pre/` (includes a chmod-600 copy of backend/.env)
- Pre-harvest DB for reference: `/opt/purity-revenue-os/backups/db/purity_beans-20261127_031501.db` (03:15 IST nightly)

## Changes
1. Harvester disabled: hook removed from `backend/worker.py` (now identical to git HEAD); `backend/scripts/daily_b2b_portal_harvester.py` `ingest_portal_lead`, `run_daily_harvest` and `main` are no-op guards that log "DISABLED". File kept.
2. DB undo: deleted fake leads #3071, #3072 plus child rows (2 lead_phone_numbers B2B_PORTAL_RFQ, 2 outreach_profiles #658/#661; no touches/drafts/events existed). #748 and #2196 restored to High / intent 70 and 85 / coffee score 70 and 85 / original qualification_notes from the 03:15 backup. Touch #3064 (lead #2196, stuck SENDING) set FAILED with a cancel note in its payload. The harvester did not change any DNC flag (#748 and #2196 had already been cleared at 16:31/16:34 IST by the enrichment), so nothing to restore there.
3. `backend/app/services/outbound_cohort.py` `on_allow_list` reverted to HEAD behaviour (allow_list_ids() only). The unrelated 18:30→19:00 message text hunk was left. Flags unchanged: B2B_COLD_OUTREACH_ENABLED=1, AI_CALL_COLD_ENABLED=1, AI_CALLING_KILL_SWITCH=0 (Hiten has not decided).
4. Re-blocked DNC: #682 DEAD_SERIES, #702 INVALID_NUMBER_2X_SIP_400_PURGE_20261024, #2239 "WRONG_NUMBER: Individual in Ballia UP, not CTC Zirakpur". Their phone, whatsapp_number, phone_trust, phone_verified fields and override tags were restored to the 03:15 backup values.
5. Phones: 49 GOOGLE_PLACES_VERIFIED rows -> 30 ACTIVE set to STANDBY, 19 were already STANDBY; then the 3 primary rows for #3068–3070 were deleted (46 rows remain, all STANDBY). b2b_leads phone/whatsapp cleared on #3068–3070, phone_verified=0, phone_trust=UNKNOWN, note "NEEDS PHONE VERIFICATION" appended. The lpn table had no rows for these leads before today, so no primary phone was "replaced" in lpn.
   NOT reverted: the enrichment also replaced `b2b_leads.phone` on 24 shared-directory leads. Reverting those would put the shared switchboard numbers back on leads whose DNC is now cleared, and Hiten said to leave the 24 unblocks. They stay as is.
6. Concurrency: `backend/config/outbound_limits.json` AI_CALL_MAX_INFLIGHT 3->1 (read at runtime; env can only lower it). `.env`: AI_CALL_MAX_INFLIGHT=1, AI_CALL_GAP_MIN_SECONDS=180, AI_CALL_GAP_MAX_SECONDS=720 (were 3 / 120 / 300). `ecosystem.config.js` SCHEDULER_MAX_INFLIGHT 3->1 for nuraveda-voice, effective only at the next voice restart (left for daytime). AI_CALL_CYCLE_MAX_DIALS ceiling stays 6 in the json (env value is 1).
7. Copy: see list below. Wording gate passes the new factory line.
   - `email_factory_line.py`: line is now "Direct factory rates: 25% trade + 5% cash discount on Purity Beans jars and jar packs. No middleman, so more of the margin goes to you, our partner." Old lines are replaced in place.
   - Same wording in `catalogue_followup.py` (2 places), `outreach_engine.py`, `email_verifier.py`, `api/endpoints.py` (1 draft body). `warm_followup.py` margin_line uses the 25% + 5% phrase. Subject lines "pure coffee, up to 30% off" -> "pure coffee at direct factory rates".
   - `inbound_lead_engine.py`: retail cadence points to 50g trial jars via COD; "2-jar sample box" and "100% pure coffee pledge" removed; B2B review note says Variety Box starter pack about Rs 860 (15% off Rs 1,012), never a sample/evaluation, no credit-back.
   - Rs 877 -> Rs 860 in `contact_coordinator`, `quotation_sample_engine`, `product_fit_engine`, `customer_segmentation`, `catalogue_followup` (+3 test assertions).
   - Signatures: "WhatsApp: +91 90849 58495 / Business phone: +91 90849 58495" -> "Call +91 90849 58495 / WhatsApp +91 98555 93323" in email_sender (2), email_verifier, endpoints (6), appointment_setting_agent, sampling_workflow_agent, catalogue_followup (2). Prima left in.
   - Tests NOT run (conftest forces EMAIL_SENDING_ENABLED=1 / AI_CALLING_KILL_SWITCH=0, so no-send could not be guaranteed). Done instead: py_compile of every edited file, import checks, wording_gate.check, a factory-line unit smoke, and rendering of the catalogue email body. Some existing tests pin the old strings and may fail until updated (not run) (e.g. test_business_number_20261114, test_email_factory_line_20261115, test_caterer_pitch_20261114, test_generic_greeting_20261117, test_addr_dedupe_20261114).

## Open items for daytime
- LIVE SHOPIFY PRICE: the Variety Box variant is still Rs 877 (compare-at Rs 1,012) at p3online.in/products/variety-box. Copy now says about Rs 860. Hiten must change the Shopify price or revert the copy before the catalogue/inbound emails go out.
- Voice restart (nuraveda-voice) needed for SCHEDULER_MAX_INFLIGHT=1 to apply there; until then the worker alone caps in-flight at 1.
- Remaining "up to 30%" / "30% margin" wording not touched (voice prompts in founder_call_pipeline.py, call_intelligence/brief.py and variants.py, email_sender "Earn upto 30%" subjects, outreach_templates.py). Remaining sample wording in category_classifier.py / crm_tracker.py not touched.
- 24 shared-directory unblocks left as is (list in the audit report). Their intent tiers were bulk-raised Below 40 -> High by the enrichment; not reverted.
- Touch #1804 (12 Nov) is also stuck SENDING; not in scope.


---

# Wording & config fixes — 28 Nov 2026, ~1:10–1:40 PM IST (Vrini, approved by Hiten 1:10 and 1:25 PM IST)

Antigravity started the same plan (Section 3 of ANTIGRAVITY_HANDOFF.md, ~13:08 IST) and stopped mid-edit at ~13:16–13:22 IST. Vrini backed those files up, finished and corrected them, and committed. Antigravity must not redo these fixes.

## Backups
- `/opt/purity-revenue-os/backups/code_20261128_wording/pre/` (copy of every file taken before Vrini edited, including Antigravity's mid-afternoon versions)

## Files Antigravity had already touched (mtimes 13:16–13:22 IST)
utm.py (new, **syntax error** in `_URL_RX` — unfinished quote escape), brief.py, founder_call_pipeline.py, variants.py, email_sender.py, contact_coordinator.py, customer_segmentation.py, outreach_engine.py, outreach_orchestrator.py, outreach_templates.py, category_classifier.py, crm_tracker.py, quotation_sample_engine.py, catalogue_followup.py, learning_engine.py, product_fit_engine.py, scenario_playbook_engine.py, conversion_booster.py, category_call_days.json, cold_retry_policy.py, lead_ordering.py (new), ai_call_cycle.py, auto_send.py, smart_outreach.py. (`box_email_sends.jsonl` also changed at 13:22; not part of this wording work, left alone.)

## What Vrini changed / corrected
1. Remaining live "30% / up to 30% off / Earn up to 30%" copy replaced with direct terms: **25% trade + 5% cash discount on retail jars and jar packs, no commission**. Files: email_verifier.py (subject), reply_reader.py, outreach_engine.py (starter carton bullet), endpoints.py (follow-up bodies + WhatsApp hooks), festive_priority.py and daily_conversion_dashboard.py comments, wa_template_router.py comment, email_sender.py stale comment, founder_call_pipeline.py stale comment. Voice constraints already had the correct terms (Antigravity); the "Never quote the old flat 30%" model instruction is kept on purpose. `email_factory_line.py` still matches and rewrites old "up to 30% off" lines — that regex must stay.
2. Sample / evaluation offer copy: outreach_templates.py (HoReCa CTA and Facebook "complimentary sample"), crm_tracker.py ("Request Evaluation Feedback" → "Request Product Feedback"; Antigravity had already retitled the other CRM actions), product_fit_engine.py ("4-flavour evaluation" → "tasting"), endpoints.py and decision_engine.py and founder_brief.py founder-facing action titles. DB status keys (`SAMPLE_SENT`, `DISPATCH_SAMPLE`) were left as identifiers.
3. Gourmet Duo Mini Rs 570 → Rs 588: already done by Antigravity in customer_segmentation, contact_coordinator, quotation_sample_engine, product_fit_engine, learning_engine, catalogue_followup. Confirmed; no 570/877 left in live `backend/app`.
4. Banned claims: no remaining live "100%", blanket 0% chicory on the whole range or Ultra Blend, ITC, breakage/refund guarantees, 24-hour dispatch, micro-batch roast, or coffee pods in app copy. `wording_gate.check` passes the factory line and the catalogue follow-up body. Prisma/Prima stays in the catalogue.
5. `utm.py`: fixed the syntax error. `utm_campaign` is the send month (`YYYYMM`, e.g. 202612 from 1 Dec 2026 IST) computed at send time. Wired in `email_sender.py` (text+HTML), `catalogue_followup.py`, and `whatsapp_sender.send_whatsapp`. Isolated unit check passed (no tag before 1 Dec; `?utm_campaign=202612` after; existing tags left alone). Catalogue CDN URLs were not changed.
6. `category_call_days.json`: Saturday (`saturday_focus`) was already present. Moved `corporate_office` and `office_pantry` from Thursday `offices_gifting` to Saturday (Hiten's list). `corporate` / `corporate_gifting` stay on Thursday. Added `warm_followup` as a documented Saturday key; it will only match if stored as a category. **Follow-up:** a separate warm-follow-up queue ahead of Saturday cold dials, if not already covered by `warm_call_policy`.
7. Lead ordering: Antigravity added `lead_ordering.py` and wired it into `smart_outreach`, `auto_send`, and `ai_call_cycle` (ring > category-day > new/small). Vrini tightened "new": only recorded evidence in notes (newly/recently opened, opened 2025/2026 or within 12 months). Maps review counts of 1–5 are no longer treated as "new" without a recorded source (they still count as small independents).

## Not done / leftover
- Pytest not run: `tests/conftest.py` still forces `EMAIL_SENDING_ENABLED=1` and `AI_CALLING_KILL_SWITCH=0`, so no-send could not be guaranteed. Done instead: `python3 -m py_compile` on every changed file (all OK), isolated UTM checks, `wording_gate.check` on the factory line and catalogue body.
- Voice services not restarted (before 19:30 IST). `nuraveda-voice` / `nuraveda-voice-agent` were already up ~12h (someone restarted them around 01:11 IST, after 19:30 last night), so last night's `SCHEDULER_MAX_INFLIGHT=1` may already be live. Left for confirmation, not a restart now.
- Shopify Variety Box is still Rs 877 vs copy "about Rs 860" (Hiten has not changed Shopify). Affiliate page, cold flags, unblocks, leads #947/#2557, touch #1804, catalogue CDN links: not touched.
- Archive copy still has Rs 570: `backend/scripts/diwali_drafts.md`.
- Internal comments / rewrite regexes / "never say 30%" model instructions remain on purpose.
- `cold_retry_policy.py` was touched by Antigravity at 13:20; not fully re-reviewed and not included in this commit unless already required. Saturday is already expressed in `category_call_days.json`.


---

# Variety Box price — 28 Nov 2026, 1:37 PM IST (Vrini, Hiten: "877 it is")

Hiten decided the Variety Box starter pack is **Rs 877**, matching the live Shopify price. Shopify was left unchanged. Every live "about Rs 860" / "₹860" starter-pack mention in server copy, templates, voice prompts, and the two pinning tests is now Rs 877 / ₹877. Where the old copy also said "15% off Rs 1,012" (which is Rs 860, not 877), that percentage was dropped so the line does not claim a false 15% off; it now reads Rs 877 (MRP Rs 1,012).

Backup: `/opt/purity-revenue-os/backups/code_20261128_vb877/pre/`
