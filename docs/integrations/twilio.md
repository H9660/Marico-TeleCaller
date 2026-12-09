# Contract note: Twilio outbound calls and bidirectional Media Streams (M13)

**Scope:** phone calls for the Voice Gateway (M13, ADR-017 amendment of 2026-12-10). Covers:
- placing an outbound call with Twilio's REST API;
- the bidirectional audio stream over a WebSocket (`<Connect><Stream>`);
- the call status callback and request signatures.

`TwilioTransport` maps the stream onto the same `Transport` interface as the browser and
Exotel, so nothing past the gateway knows which phone provider carried the call.

Written from Twilio's official docs, read on 2026-12-10 (sources at the end). **UNCONFIRMED**
marks what the docs do not state, or where pages disagree. Each such point is a live check, and
must not be relied on before that.

## Account
- **Account SID** (`AC…`): every REST URL contains it.
- **Credentials:** an API key SID (`SK…`) and its secret, or the Account SID and its Auth Token.
  Twilio's examples use the API key pair as HTTP Basic auth (`-u $TWILIO_API_KEY:$TWILIO_API_SECRET`)
  with the Account SID in the URL. "For local testing, you can use your Account SID and Auth token."
- **Auth Token:** also the key that signs Twilio's requests to us (see "Signatures").
- **A `From` number:** "must be a Twilio number or a verified outgoing caller ID".
- **A public `wss://` server on TCP 443** that "can validate the `X-Twilio-Signature` header".

## Placing a call
`POST https://api.twilio.com/2010-04-01/Accounts/{AccountSid}/Calls.json`, form-encoded.

| Parameter | Use |
|---|---|
| `To` (required) | the retailer's (consenting test) phone, E.164 |
| `From` (required) | our Twilio number |
| `Url` | where Twilio fetches the call's TwiML. We serve `<Response><Connect><Stream url="wss://…"/></Connect></Response>` there. Inline `Twiml` (at most 4000 characters) is refused on a trial account; see "Measured". |
| `StatusCallback` | our status URL. It needs a valid hostname, with no underscores. Without `StatusCallbackEvent`, "we will send the `completed` status". |
| `StatusCallbackEvent` | `initiated`, `ringing`, `answered`, `completed`. The Call resource page says to send each in a separate parameter; a tutorial says to separate them with spaces. We send separate parameters. |
| `StatusCallbackMethod` | `POST` (the default). |
| `Timeout` | seconds to ring: default 60, maximum 600. |
| `TimeLimit` | maximum call length in seconds; limits depend on the account. |

- **Response:** JSON with `sid` (`CA` + 32 hex), `status` (`queued`, `ringing`, `in-progress`,
  `completed`, `busy`, `failed`, `no-answer`, `canceled`), and more.
- **Rate:** "one CPS for calls created via `POST`" by default; calls beyond it are queued.
- **UNCONFIRMED:** the error body format and error codes were not in the sections read. We keep
  only the HTTP status, never the body.

## The bidirectional Media Stream
- **Starting it:** "To start a bidirectional Media Stream, use `<Connect><Stream>`". A call has
  "only one bidirectional Stream active at a time". `<Connect><Stream>` blocks later TwiML until
  the WebSocket disconnects. Without an `action`, `<Connect>` then finishes, and "if there is no
  further verb, Twilio will end the phone call".
- **The `<Stream url>` attribute:**
  - "`wss` is the only supported protocol";
  - query strings are **not** allowed, so the per-call token goes in the path;
  - `<Parameter name value>` children (name plus value under 500 characters) arrive in
    `start.customParameters`.
- **Connection:** Twilio opens the WebSocket.
- **Signature on the handshake:** "try appending a trailing `/`" when validating a voice WSS
  handshake, which implies the handshake is signed. The exact form is UNCONFIRMED, so the
  per-call token is what we check there.
- **Audio:** `audio/x-mulaw`, 8000 Hz, one channel, always, in both directions.
  - The payload is base64 raw µ-law with no file header.
  - Our audio "can be of any size" and plays in the order sent. We send 100 ms chunks (800
    bytes), so `clear` stays responsive.
  - Bidirectional streams receive only the inbound (caller) track.

### Messages from Twilio
Every message has `event`, `sequenceNumber` (a string from "1") and `streamSid`.
- `connected`: `{"event": "connected", "protocol": "Call", "version": "1.0.0"}`. Always first.
- `start`, once:
  ```json
  {"event": "start", "sequenceNumber": "1", "streamSid": "MZ…",
   "start": {"streamSid": "MZ…", "accountSid": "AC…", "callSid": "CA…",
             "tracks": ["inbound"], "customParameters": {},
             "mediaFormat": {"encoding": "audio/x-mulaw", "sampleRate": 8000, "channels": 1}}}
  ```
- `media`: `"media": {"track": "inbound", "chunk": "1", "timestamp": "5", "payload": "<base64>"}`.
- `mark`: `"mark": {"name": "<ours>"}`. Twilio sends it back "when playback ends", or at once if
  nothing is buffered.
- `dtmf`: `"dtmf": {"track": "inbound", "digit": "5"}`. Not used.
- `stop`: `"stop": {"accountSid": "AC…", "callSid": "CA…"}`. For a bidirectional stream, "a
  Stream stops when the call ends or when your WebSocket server closes the connection".

### Messages we send
- `media`: `{"event": "media", "streamSid": "MZ…", "media": {"payload": "<base64 µ-law>"}}`
- `mark`: `{"event": "mark", "streamSid": "MZ…", "mark": {"name": "<label>"}}`
- `clear`: `{"event": "clear", "streamSid": "MZ…"}` empties the buffered audio, and "any
  pending `mark` messages are returned to you". So after a `clear`, marks echo for audio that
  was never played. The transport discards the marks from before each `clear` (they carry its
  run number), so they never count as heard.

### Ending the call
- **Our side:** closing the WebSocket ends the stream. With our TwiML (no `action`, nothing
  after `</Connect>`), Twilio then ends the call.
  - **UNCONFIRMED:** the `<Stream>` page says "the only way you can stop a bidirectional Stream
    … is to end the call", which contradicts the other two pages. To be checked live.
- **Caller hangs up:** `stop`, or the socket closes.

## Status callback
- **What it carries:** the same parameters as any voice webhook: `CallSid`, `AccountSid`,
  `From`, `To`, `CallStatus`, `ApiVersion`, `Direction`, and others. A completed call adds
  `CallDuration`.
- **`CallStatus` values:** `queued`, `initiated`, `ringing`, `in-progress`, `completed`, `busy`,
  `failed`, `no-answer`, `canceled`. A call canceled while queued fires no callback.
- **Which statuses each event sends:** UNCONFIRMED beyond a summary (`answered` → `in-progress`,
  and `completed` for any ending). We treat `completed`, `busy`, `failed`, `no-answer` and
  `canceled` as terminal.
- **Method, response, retries:** POST by default. Answer `200` or `204`; no TwiML is needed.
  Retries are UNCONFIRMED.
- **Content type:** UNCONFIRMED. We accept form-encoded (expected) and JSON.

## Signatures (`X-Twilio-Signature`)
- **The algorithm:**
  1. Take the full URL Twilio requested, from `https` through the end of the query string.
  2. Sort the POST parameters by name, Unix-style and case-sensitive, and append each name and
     value with no delimiters.
  3. HMAC-SHA1 the result with the account's primary Auth Token, then base64 it.
- **Voice over HTTPS:** Twilio drops any username, password and port from the URL it signs.
- **JSON bodies:** a `bodySHA256` query parameter carries the body's hash. Not used: Twilio
  posts forms to us.
- **Status callbacks:** the docs say Twilio "cryptographically signs its requests" without
  naming status callbacks, so whether they are signed is UNCONFIRMED (live check).
  - With `TWILIO_AUTH_TOKEN` set, a status callback must carry a valid signature over the exact
    URL we gave Twilio (`PUBLIC_BASE_URL` + path).
  - It must also carry the per-call token in its path.
  - The handshake is signed too, we believe, but in a form that is UNCONFIRMED, so only the
    token is required there.

## Our setup
- **Settings** (`.env`, never committed):
  - `TELEPHONY_PROVIDER=twilio`;
  - `TWILIO_SID` (`SK…` API key or `AC…` account) with `TWILIO_CLIENT_SECRET` (the API key's
    secret);
  - `TWILIO_ACCOUNT_SID` (`AC…`, needed with an API key);
  - `TWILIO_AUTH_TOKEN` (signatures);
  - `TWILIO_FROM_NUMBER`;
  - `PUBLIC_BASE_URL`.
- **Consent (D-13):** `PHONE_TEST_NUMBERS` (the older name `EXOTEL_TEST_NUMBERS` is also read)
  lists the only numbers that can be dialled, after the do-not-call check.
- **URLs:**
  - stream: `wss://<public>/telephony/twilio/stream/<session>/<token>`
  - status: `https://<public>/telephony/twilio/status/<session>/<token>`
- **Trial accounts:** Twilio limits trial accounts (verified numbers only, a trial message
  before the call). The pages read do not describe this, so check the account's limits before
  the first call.

## Measured (live, 2026-12-10, trial account)
- The first call request was refused with HTTP 400, error `code` 0: "Invalid or disallowed
  parameters provided - trial accounts have limited parameter access".
- Narrowed one parameter at a time. Refused: inline `Twiml` (even alone with `To` and `From`)
  and `StatusCallbackMethod`. Accepted: `To`, `From`, `Url` and `StatusCallback`.
- **Change:** the call now sends only those four. Twilio fetches the `<Connect><Stream>`
  instructions from `https://<public>/telephony/twilio/twiml/<session>/<token>`. That endpoint
  needs the per-call token and, with `TWILIO_AUTH_TOKEN` set, a valid signature.
- Without `StatusCallbackEvent`, Twilio sends the `completed` callback, which carries the
  terminal status.
- `TimeLimit`, `Timeout` and `StatusCallbackEvent` were not tested without `Twiml`, so whether
  a trial account accepts them is unknown. They are not sent.

## Live checks (first consented call)
1. The API key pair is accepted on `Calls.json`, and the response shape.
2. Twilio connects to our `wss://` path with the path and token unchanged.
3. Status callbacks: signed or not; form or JSON; the statuses sent for each event.
4. Marks echo after playback, and `clear` returns the pending marks.
5. Closing our socket ends the call.
6. Barge-in stop latency on a phone call (plan M13 acceptance).

## Sources (read 2026-12-10)
- Media Streams WebSocket messages: https://www.twilio.com/docs/voice/media-streams/websocket-messages
- Media Streams overview: https://www.twilio.com/docs/voice/media-streams
- TwiML `<Stream>`: https://www.twilio.com/docs/voice/twiml/stream
- TwiML `<Connect>`: https://www.twilio.com/docs/voice/twiml/connect
- Call resource (create a call, status callback): https://www.twilio.com/docs/voice/api/call-resource
- Voice webhook request parameters: https://www.twilio.com/docs/voice/twiml#request-parameters
- Making outbound calls: https://www.twilio.com/docs/voice/tutorials/how-to-make-outbound-phone-calls
- Webhook security: https://www.twilio.com/docs/usage/security
