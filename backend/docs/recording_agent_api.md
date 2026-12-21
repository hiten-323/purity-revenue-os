# Purity Beans Recording Agent API

Version: `purity.recording-agent.v1`

This is a read-only REST interface for Gemini and other authorised assistants.
Original audio remains on the private VPS under the configured recordings
directory. The API never exposes filesystem paths, phone numbers, email
addresses, or write actions.

## Authentication

Send one of these headers on every request:

- `Authorization: Bearer <token>`
- `X-Recording-Agent-Token: <token>`

The server prefers `RECORDING_AGENT_API_TOKEN`. If it is not configured, it
uses the existing `OUTREACH_STATUS_API_TOKEN` for backward-compatible setup.
It deliberately does not accept the broad `API_ADMIN_SECRET`.

Store the token in the agent's secret manager. Do not place it in prompts,
chat transcripts, source control, or a public Gemini instruction file. A
dedicated `RECORDING_AGENT_API_TOKEN` is recommended when rotating credentials.

## Endpoints

### Inventory

`GET /api/v1/recordings/summary`

Returns total call records, audio file count, total audio size, and counts by
recording date.

### Search and order

`GET /api/v1/recordings/search`

Supported query parameters:

- `q`: company, city, call summary, outcome, or transcript phrase
- `from_date`, `to_date`: inclusive calendar dates in Asia/Kolkata
- `outcome`: exact outcome (case-insensitive)
- `city`: city substring
- `connected`: `true` or `false`
- `include_transcript`: `true` to include a matched transcript (off by default)
- `sort_by`: `started_at`, `duration_seconds`, `outcome`, or `city`
- `sort_order`: `asc` or `desc`
- `limit`: 1–200 (default 50)
- `offset`: pagination offset

Example:

```http
GET /api/v1/recordings/search?q=price&from_date=2026-12-01&to_date=2026-12-13&include_transcript=true&sort_by=started_at&sort_order=desc&limit=50
Authorization: Bearer <token>
```

Results contain the call reference, lead ID and business name, city, business
type, call times, duration, connection/decision-maker flags, outcome, summary,
recording availability, and an authenticated audio URL. Phone and email fields
are intentionally excluded.

### Stream one recording

`GET /api/v1/recordings/{call_ref}/audio`

Returns the OGG audio stream after checking that the call reference exists in
the call database and that the resolved file is inside the private recordings
root. The endpoint is authenticated and sends `Cache-Control: private, no-store`.

## Suggested Gemini agent workflow

1. Call `/summary` to understand the available archive.
2. Call `/search` with dates, outcome, city, or transcript keywords.
3. Use pagination when `has_more` is true.
4. Fetch `audio_url` only when audio review is needed; send the returned audio
   bytes to the model using the Gemini integration's supported audio input.
5. Produce a structured review with call reference, observed buyer intent,
   objections, next-step recommendation, and evidence from the transcript/audio.
6. Keep recommendations advisory. The recording API cannot dial, message,
   update leads, change consent, or alter outreach gates.

Example agent requests:

- Find connected calls in Abohar where the buyer asked about price.
- List interested prospects from the last two days, newest first.
- Order calls by duration to identify unusually short conversations.
- Retrieve the audio for a specific call reference for quality review.

## Privacy and safety

- Access is read-only.
- Transcripts are opt-in on search responses.
- Audio is streamed only through an authenticated endpoint.
- Raw filesystem paths and contact phone/email fields are not returned.
- No customer audio or transcript data should be committed to the public GitHub
  repository.
- Agent output must distinguish direct evidence from inference and must not
  invent call outcomes.
