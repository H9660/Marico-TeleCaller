# Contract note: Exotel outbound calls and the Voicebot WebSocket (spike S3, M13)

**Scope:** phone calls for the Voice Gateway (M13, ADR-014, plan §5.1):
- placing an outbound call;
- the bidirectional audio stream between Exotel and our server (Exotel's "Voicebot" applet /
  AgentStream);
- the call status webhook.

The `ExotelTransport` maps this onto the same `Transport` interface as the browser (M11), so
nothing past the gateway knows it is a phone call.

Written from Exotel's official developer docs, read on 2026-12-10 (sources at the end). None of
the pages shows a date. Items marked **UNCONFIRMED** are not stated in the docs, or the pages
contradict each other. They are settled by the first live call (see "Live checks") and must not
be relied on before that.

## Account prerequisites (docs: Getting started)
- AgentStream enabled on the account (Exotel enables it).
- API key, API token and account SID.
- An ExoPhone (virtual number), used as the caller ID.
- "A publicly reachable WebSocket endpoint (`wss://`)". Exotel connects to us, so a laptop
  needs a tunnel; see "Our setup".

## REST API
- **Auth:** HTTP Basic: username = API key, password = API token. "Do not put them in the URL."
- **Regional host:** Singapore `api.exotel.com` ("default for most accounts"); Mumbai
  `api.in.exotel.com`. "Using the wrong regional endpoint will result in authentication
  failures." Base URL: `https://<host>/v1/Accounts/<account_sid>/`.
- **Rate limit:** Voice v1, 200 requests/min per account; HTTP 429 beyond it.
- **Error body:** `{"RestException": {"Status": <code>, "Message": "..."}}`. Documented codes:
  401, 403, 404, 429; 400 for invalid AMD parameters. The full error list is UNCONFIRMED.

### Placing an outbound call
`POST /v1/Accounts/<account_sid>/Calls/connect` (form-encoded).

The docs describe two ways to use it:

1. **Straight to a WebSocket** (Getting started), with `From`, `CallerId`,
   `StreamUrl=wss://<public host>/<path>` and `StreamType=bidirectional`. No call flow needs to
   be built in the dashboard. **We use this.**
   - **UNCONFIRMED:** the API reference does not document `StreamUrl` or `StreamType`, and other
     `StreamType` values are not stated.
2. **Into a call flow** (API reference), with `Url=http://my.exotel.com/<sid>/exoml/start_voice/<app_id>`
   whose flow holds a Voicebot applet. This is the fallback if option 1 is refused.

| Parameter | Required | Meaning (docs) |
|---|---|---|
| `From` | yes | "The phone number to call first": the retailer's number. |
| `CallerId` | yes | "Your ExoPhone/virtual number." |
| `Url` | yes in option 2 | Flow URL. |
| `CallType` | no | `trans` for transactional calls. |
| `TimeLimit` | no | Maximum call duration in seconds, up to 14400. |
| `TimeOut` | no | Seconds of ringing before the call counts as unanswered. |
| `StatusCallback` | no | Webhook URL for call status. |
| `StatusCallbackEvents` | no | `terminal`, `answered` or both. The array encoding is UNCONFIRMED. |
| `StatusCallbackContentType` | no | `multipart/form-data` (default) or `application/json`. |
| `CustomField` | no | Metadata passed to the flow. |
| `MachineDetection` / `AsyncAmd` / `AsyncAmdStatusCallback` | no | Answering-machine detection. Not used. |

**Response:** a `"Call"` object with `Sid`, `Status` (e.g. `queued`, `in-progress`),
`Direction` (`outbound-api`), `DateCreated`, etc. The getting-started page writes `call.sid`;
we read `Call.Sid`, which the API reference shows. Whether a `.json` suffix is needed for a JSON
response is UNCONFIRMED: we request `Calls/connect.json` and also accept a `Call` object
without it.

### Status callback (webhook)
- **When and how:** an HTTP POST to `StatusCallback` "when the call reaches a terminal state",
  plus on `answered` if requested with `StatusCallbackEvents`.
- **Always included:** `CallSid`, `Status` (terminal: `completed`, `failed`, `busy`,
  `no-answer`), `DateUpdated` (`YYYY-MM-DD HH:mm:ss`), `RecordingUrl` (if recording).
- **With `StatusCallbackEvents`:** also `EventType`, `From`, `To`, `StartTime`, `EndTime`,
  `ConversationDuration`, `Direction`, `CustomField` and `Legs` (each with `Status`,
  `OnCallDuration`).
- **Delivery:** "may be delayed or fail"; Exotel may retry when we do not answer with 2xx, with
  no schedule stated. Answer HTTP 200. Use `CallSid` for idempotency.
- **Authentication: there is no signature.** The docs advise checking source IP ranges (list
  from Exotel support). **Consequence for M13:** plan M13's "an unsigned webhook is rejected"
  cannot use an Exotel signature. We put a per-call secret token in the `StatusCallback` URL
  that we give Exotel, and reject callbacks without a valid one. See "Our setup".

## The Voicebot WebSocket (bidirectional stream)
- **Connection:** Exotel opens the WebSocket to the URL we gave it ("sends the caller's voice
  data to your WebSocket endpoint").
- **Authentication offered:**
  - IP whitelisting, arranged with Exotel; or
  - Basic auth, written as `wss://<API_KEY>:<API_TOKEN>@host/path` and "transmitted as
    `Authorization: Basic base64(API_KEY:API_TOKEN)`".

  With `StreamUrl` we use a per-call secret token in the URL path instead, like the webhook.
  Whether Exotel forwards query strings and path segments unchanged is UNCONFIRMED (live
  check).
- **Sample rate:** `8000` (default), `16000` or `24000`, chosen with `?sample-rate=<rate>` on the
  URL. The `start` event reports the rate in use (`media_format.sample_rate`). The same page
  also calls the audio "16-bit, 8kHz", so **the transport reads the rate from `start`**
  and never assumes it.
- **Audio:** raw/slin, 16-bit little-endian, mono PCM, base64 in JSON.
- **Chunks we send:**
  - **multiple of 320 bytes:** stated plainly;
  - **minimum and maximum size:** "minimum 3.2 KB (100ms of data)" and a maximum of 100 KB, with
    smaller chunks distorting and larger ones timing out.

  The 100 ms arithmetic only holds at 16 kHz, so the exact minimum is UNCONFIRMED. We send
  100 ms chunks at the rate in use, padded with silence to a multiple of 320 bytes.
- **Pacing:** not stated (UNCONFIRMED). We pace sends in real time, as for the browser, so
  `clear` has little queued audio to drop.

### Events from Exotel
- `{"event": "connected"}`
- `start`:
  ```json
  {"event": "start", "sequence_number": 1, "stream_sid": "...",
   "start": {"stream_sid", "call_sid", "account_sid", "from", "to", "custom_parameters": {},
             "media_format": {"encoding": "raw", "sample_rate": "8000", "bit_rate": "128"}}}
  ```
- `media`: `{"event": "media", "sequence_number", "stream_sid", "media": {"chunk", "timestamp", "payload": "<base64>"}}`
- `dtmf`: `{"event": "dtmf", ..., "dtmf": {"duration": "200", "digit": "5"}}`. Not used.
- `mark`: `{"event": "mark", ..., "mark": {"name": "<label>"}}`: the audio we sent before that
  mark "has finished playing".
- `stop`: `{"event": "stop", ..., "stop": {"call_sid", "account_sid", "reason"}}`, where reason
  is `stopped` (the applet ended) or `callended` (the caller hung up).

Numbers arrive as strings in places (`sample_rate`, `timestamp`; the field table types
`sequence_number` as a string). The transport converts them and does not rely on the type.

### Events we send
- `media`: `{"event": "media", "stream_sid": "<sid>", "media": {"payload": "<base64>"}}`
- `mark`: `{"event": "mark", "stream_sid": "<sid>", "mark": {"name": "<label>"}}`. Exotel sends
  the same name back once everything before it has played. **This gives the playback position**
  the gateway needs to know what the retailer heard (ADR-013).
- `clear`: `{"event": "clear", "stream_sid": "<sid>"}`: "removes all queued (unplayed) audio".
  It only drops audio that has not started playing, hence small chunks. This is barge-in.
- The field table marks `stream_sid` as not required, but every example sends it, so we always
  send it.

### Ending a call
- **Our side:** the bot closes the WebSocket when the conversation is over, and the stream
  closes before the next applet runs.
- **Caller hangs up:** Exotel sends `stop` with reason `callended`.
- **UNCONFIRMED:** what Exotel does with the call when our socket closes during a
  `StreamUrl` call. We expect a hang-up, to be checked live. Maximum stream duration, keepalive
  and timeouts are not stated either.

## Our setup (M13)
- **Settings** (`.env`, never committed):
  - `EXOTEL_API_KEY`, `EXOTEL_API_TOKEN`, `EXOTEL_ACCOUNT_SID`;
  - `EXOTEL_SUBDOMAIN` (`api.exotel.com` or `api.in.exotel.com`);
  - `EXOTEL_CALLER_ID` (the ExoPhone);
  - `PUBLIC_BASE_URL` (the public `https://` address of this app, e.g. a tunnel).
- **Consent (D-13):** only numbers in `EXOTEL_TEST_NUMBERS` can be dialled, a map from workbook
  retailer ID to a consenting test phone. It lives only in `.env`, never in the database, logs
  or code (NFR-32). Every other retailer is refused before any request to Exotel. Do-not-call
  is checked first and can never be overridden.
- **Per-call secret:** each call gets a random token, stored hashed with the call. The stream
  URL (`wss://<public>/voice/exotel/<session>/<token>`) and the status callback
  (`https://<public>/webhooks/telephony/exotel/<session>/<token>`) carry it. A request without
  the right token is refused, and is treated as replayed after the call has ended.
- **Dedupe:** a status callback is applied once per (`CallSid`, `Status`). A repeat answers 200
  and changes nothing.

## Live checks (first consented call)
1. `StreamUrl` and `StreamType=bidirectional` are accepted on `Calls/connect`, and the response
   shape.
2. Exotel connects to our `wss://` path with the path and token unchanged.
3. The `start` event: the `media_format` at `?sample-rate=16000`.
4. The chunk size accepted without distortion, and whether `mark` and `clear` behave as
   described.
5. What happens to the call when we close the socket.
6. Barge-in stop latency on a phone call (plan M13 acceptance).

## Sources (read 2026-12-10)
- Stream and Voicebot applet: https://developer.exotel.com/docs/agentstream/stream-voicebot-applet
- Getting started with AgentStream: https://developer.exotel.com/docs/agentstream/getting-started
- Connect number to call flow: https://developer.exotel.com/docs/voice-v1/api-reference/connect-to-flow
- Status callback: https://developer.exotel.com/docs/voice-v1/api-reference/status-callback
- Authentication: https://developer.exotel.com/docs/references/authentication
