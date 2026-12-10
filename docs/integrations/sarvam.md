# Contract note: Sarvam streaming STT and TTS (spike S2)

**Scope:** the two Sarvam APIs the Voice Gateway (M11) would use: realtime streaming
speech-to-text and streaming text-to-speech, both over WebSocket (ADR-017). Sarvam is still
the chosen provider (ADR-020, accepted 2026-12-08; ADR-012 named it as the candidate).

Written from Sarvam's official docs, read on 2026-12-08 (sources at the end). Items marked
**UNCONFIRMED** are not stated in those pages. Items marked **LIVE** were checked with
`scripts/probe_sarvam.py` against the real service (results in "Measured" below).

## Auth (both APIs)
- Header `api-subscription-key: <key>` on the WebSocket upgrade. `Authorization: Bearer <key>`
  is also documented for TTS. The key cannot go in the query string.
- Browsers cannot set headers; Sarvam documents a subprotocol `api-subscription-key.<key>`.
  We will not use it: the browser talks to our gateway, and only the backend holds the key.
- A bad key is rejected before the socket opens (HTTP 403). STT may instead close with 1003.
- Credits exhausted: HTTP 402 `insufficient_quota_error` (separate from 429).

## Speech-to-text: realtime streaming (`saaras:v4`)
Sarvam documents two STT sockets. We use the newer **realtime** one, which the docs
recommend for new work. The legacy `/speech-to-text/ws` has different message shapes and
no partial transcripts, so it is not used.

**URL:** `wss://api.sarvam.ai/speech-to-text-realtime/ws?<query>`

| Query parameter | Value we use | Notes from the docs |
|---|---|---|
| `language_code` | the call language, e.g. `hi-IN` | **required**. `auto` detects the language (adds `language`, `language_confidence` to finals) |
| `model` | `saaras:v4` | the only current value |
| `stream_type` | `balanced` (try `fast`) | `fast` = lowest latency, `balanced` = default, `simulated` = no partials |
| `endpointing` | `vad` | server VAD ends each utterance. `manual` = we send `speech_start`/`speech_end`/`flush` |
| `encoding` | `linear16` (browser), `mulaw` (Exotel, if S3 confirms 8 kHz mu-law) | mono only; also `linear32`, `alaw` |
| `sample_rate` | `16000` browser, `8000` telephony | only 8000 or 16000; anything else closes with 4000 |
| `silence_duration_ms` | default 1000 | end-of-turn silence. Directly adds to response time; tune in M11 |
| `threshold`, `prefix_padding_ms`, `min_speech_duration_ms` | defaults (0.3, 300, 250) | VAD tuning |
| `keyterms` | product names (later) | JSON array string, up to 50 items of 64 chars. Could help SKU names |
| `mode` | `codemix` (since 2026-12-09) | applies to the **final** transcript only; partials are plain transcription. `transcribe`: native script, "English words use native script". `codemix`: "English words in English and Indic words in native script" (example `मेरा phone number है 9840950950`). `translit`: Latin only. `translate`: English. `verbatim`: no normalisation. Output for fully English speech with `hi-IN` is not documented: measured live. |

**Client → server** (JSON, `event` field):
- `{"event": "audio_input", "audio": "<base64 PCM>"}`: send ~100 ms frames. Frames over
  500 ms (16,000 bytes at 16 kHz) are rejected on `fast` with the non-fatal `chunk_too_large`.
- `{"event": "config.update", ...}`: changes `language_code`, `prompt`, `mode`, etc. at the next
  utterance boundary. This is how the LanguageManager (ADR-015) switches language mid-call.
- `{"event": "end"}` finishes the last utterance and closes. `{"event": "ping"}` keeps it alive.

**Server → client** (JSON, `event` field):
- `session.begin`: `request_id` and the echoed config.
- `vad.speech_start` / `vad.speech_end`: `utterance_idx`, `confidence`. **`vad.speech_start` is
  our barge-in trigger** while the agent is speaking (ADR-013).
- `transcript.partial`: `utterance_idx`, `text` (plus `language` in `auto`).
- `transcript.final`: `utterance_idx`, `text`; `language` and `language_confidence` only in
  `auto`; `start_s`/`end_s` only with `return_timestamps=true`.
- `session.end`: `request_id`, `total_duration_s`, `total_utterances`, `audio_duration_s` (billed).
- `error`: `code`, `message`, `is_fatal`, optional `status_code`. Codes: `invalid_request`,
  `invalid_model`, `invalid_subscription_key` (401), `inactivity_timeout` (408) are fatal;
  `chunk_too_large`, `invalid_config` are not.
- Close codes: 1003 key/rate/quota, 1008 no audio for 60 s, 1011 server error (retry with
  backoff), 4000 bad parameter or account not enabled.

**Not provided:** no per-word or per-utterance *transcription confidence* in realtime STT.
CS18 ("low STT confidence on a SKU or quantity, reprompt") cannot use a provider confidence
score; it must rely on the backend's own checks (unknown product, implausible quantity) and
the read-back before confirmation, which the orchestrator already enforces.

**UNCONFIRMED:** maximum session length (a "max duration" close is mentioned, no value);
concurrency limit per plan; any latency figure; whether `language_code=auto` handles
Hindi-English code-mixing as one language.

## Text-to-speech: streaming (`bulbul:v4-flash`)
**URL:** `wss://api.sarvam.ai/text-to-speech/ws?model=bulbul:v4-flash&send_completion_event=true`
(the model can only be set in the URL; default is `bulbul:v3`).

**Client → server** (JSON, `type` field):
1. `{"type": "config", "data": {"language_code": "hi-IN", "speaker": "aparna_hi_customer",
   "output_audio_codec": "linear16", "speech_sample_rate": 16000, "pace": 1.0}}` must come
   first. `language_code` and `speaker` are required. Other fields: `pitch`, `loudness`,
   `temperature`, `output_audio_bitrate`, `enable_preprocessing` (numbers/dates/currency),
   `dict_id` (pronunciation dictionary), `min_buffer_size` (30–200 chars, default 50),
   `max_chunk_length` (50–500, default 150). A later `config` changes voice or language.
2. `{"type": "text", "data": {"text": "..."}}`: 1–2,500 chars (under 500 advised for latency).
   Text is buffered until `min_buffer_size` is reached.
3. `{"type": "flush"}` synthesises whatever is buffered. We flush at each sentence end of the
   streamed LLM reply.
4. `{"type": "ping"}`: the socket closes after 60 s with no messages.

**Server → client:** `{"type": "audio", "data": {"content_type", "audio": "<base64>",
"request_id"}}`; `{"type": "event", "data": {"event_type": "final"}}` after each flush (needs
`send_completion_event=true`); `{"type": "error", "data": {"message", "code"}}` (422 bad
value/speaker, 400 unsupported setting, 408 idle, 500 server). Errors are in-band and the
socket usually stays open.

**Codecs and rates:** `linear16` (raw PCM), `mulaw`, `alaw`, `wav`, `mp3`, `aac`, `flac`, `opus`
at 8000, 16000, 22050 or 24000 Hz. So TTS can emit exactly what each transport needs
(16 kHz PCM for the browser, 8 kHz mu-law for telephony) with no resampling in the gateway.

**Barge-in (ADR-013): there is no cancel message.** The documented way is: stop local
playback, **close the TTS socket** (the server then stops generating), and open a new one for
the next reply. Consequences for M11:
- Keep one spare TTS socket open and configured, so a barge-in does not add a connect to
  the next reply. The probe measures close and reopen times.
- Send the reply as short sentences, so less unplayed audio is thrown away.
- What was actually played is tracked by the gateway (playback position), never by TTS.

**Voices:** v4-flash speaker IDs are `<name>_<language>_<style>` and only valid on v4-flash
(v3 names like `shubh` are rejected, and the reverse). Sarvam's own picks for customer care:
`aparna_hi_customer`, `shubh_hi_customer` (Hindi); `simran_en_customer`,
`aparna_en_companion` (English). Hinglish personas use the `enhi` tag, e.g.
`simran_enhi_customer`. **UNCONFIRMED:** which `language_code` an `enhi` voice expects.
Indic text should be sent in native script; romanised Hindi "significantly reduces" quality.

## Languages vs the workbook (10 retailer languages)
| Workbook language (retailers) | STT realtime code | TTS code | Gap |
|---|---|---|---|
| Hindi (30) | `hi-IN` | `hi-IN` | |
| Tamil (15) | `ta-IN` | `ta-IN` | |
| Gujarati (10) | `gu-IN` | `gu-IN` | |
| Marathi (10) | `mr-IN` | `mr-IN` | |
| Telugu (10) | `te-IN` | `te-IN` | |
| Kannada (5) | `kn-IN` | `kn-IN` | |
| Bengali (5) | `bn-IN` | `bn-IN` | |
| Malayalam (5) | `ml-IN` | `ml-IN` | no dedicated v4-flash persona ("works with any v4 persona") |
| Odia (5) | **`or-IN`** | **`od-IN`** | the two APIs use different codes; the adapter maps them |
| Assamese (5) | `as-IN` | **not supported** | **TTS cannot speak Assamese** |

**Decided (owner, 2026-12-08; plan D-8): Assamese retailers are offered Hindi or English.**
STT understands Assamese but TTS cannot speak it. At call start the agent asks whether Hindi or
English is fine and records the answer, and the LanguageManager (ADR-015, M10) serves that
language. A second TTS provider for `as-IN` (NFR-42) stays possible later behind the adapter.

## Pricing (pay-as-you-go, ₹, excluding GST; same price for REST and streaming)
- STT: ₹0.49 per minute of audio, billed per second (`session.end.audio_duration_s`).
- TTS: `bulbul:v4-flash` ₹2.00 per 1,000 characters; `bulbul:v3` ₹3.00.
- ₹100 free credit on signup. Rate limits (pay-as-you-go): 150 requests/min each for STT and
  TTS. WebSocket connections opened in a fast burst can be refused (1003) below that limit.

**Estimate per call (assumptions, not measured):** a 3-minute call with the retailer's audio
streamed for the whole call (₹1.47) and about 1,200 characters of agent speech (₹2.40) is
about **₹3.9 per call** for speech, before the LLM and telephony. The retailer's audio has to
stream even while the agent speaks, because barge-in depends on `vad.speech_start`, so STT
time is roughly the call length. Silence is billed (LIVE, see "Measured").

## Measured (LIVE, 2026-12-08)
`scripts/probe_sarvam.py`, from a home connection in India, pay-as-you-go key. The probe speaks
a synthetic agent sentence with TTS, streams that audio into STT at real-time pace in 100 ms
frames followed by 2 s of silence, and compares the transcript with the sentence.

**Confirmed against the docs (LIVE):** header auth; every STT and TTS message and field used
above; `linear16` TTS output is raw PCM (`content_type` `audio/pcm`, no WAV header); the `final`
completion event; `vad.speech_start`/`vad.speech_end` and partials on realtime STT; the
`or-IN`/`od-IN` split for Odia; v4-flash speaks Malayalam and Odia with a Hindi persona
(`aparna_hi_customer`); closing the TTS socket mid-reply works and a fresh socket is usable at
once. **Silence is billed:** `audio_duration_s` equalled the audio sent, including the 2 s of
silence.

| Measure (median of runs) | Result |
|---|---|
| TTS: text sent → first audio | 155–250 ms in all 10 languages (one Odia run 361 ms, one 8 kHz run 780 ms) |
| TTS: text sent → whole sentence (~6 s of audio) | 0.65–0.9 s, i.e. far faster than real time |
| TTS / STT socket connect | ~200–250 ms each |
| Barge-in: close the TTS socket | 36–57 ms (one 265 ms outlier) |
| Barge-in: open and configure a fresh TTS socket | 200–350 ms (so keep a spare socket open) |
| STT: end of speech → final transcript, defaults (`balanced`, silence 1000 ms) | 1.2–1.5 s |
| STT: same with `stream_type=fast`, `silence_duration_ms=500` | 0.72–0.9 s (Malayalam 1.09 s) |
| STT: same with `fast`, silence 700 ms | 0.95–1.06 s |
| STT: first partial after audio starts | ~1.2–1.4 s `balanced`; 0.67–0.92 s `fast` |
| Transcript match (character similarity) | 0.99–1.00 in all 10 languages, at 16 kHz and at 8 kHz |

Languages run: `hi-IN`, `en-IN`, `ta-IN`, `gu-IN`, `mr-IN`, `te-IN`, `kn-IN`, `bn-IN`, `ml-IN`,
`od-IN`. Voices used: Hindi `aparna_hi_customer`, English `simran_en_customer`, Tamil
`aravind_ta_ads` (Tamil has no customer or conversational persona), Gujarati `pooja_gu_customer`,
Marathi `ishita_mr_conversational`, Telugu `pooja_te_conversation`, Kannada
`chaitra_kn_conversation`, Bengali `roopa_bn_conversational`, Malayalam and Odia
`aparna_hi_customer`.

**What this does and does not show.** The STT input was Sarvam's own clean synthetic speech,
so the match ratios are a best case: they prove the contract and the language plumbing, not
accuracy on real retailers with shop noise, phone lines, accents and Hinglish. Real-speech
accuracy is measured in M11 with recorded audio fixtures. The ratios also say nothing about
how natural a voice sounds; the owner should listen to the clips (`--save-dir`), especially
Malayalam and Odia spoken by a Hindi persona.

**What it means for the 2.5 s first-audible target (NFR-02):** speech costs roughly
0.75 s (STT final, with 500 ms end-of-turn silence) + 0.2 s (TTS first audio). That leaves
about 1.5 s for the LLM and tools, which today take about 2 s per Gemini request and two
requests per tool-using turn. So the LLM is the bottleneck, not Sarvam. M11 needs streaming
LLM output into TTS sentence by sentence, and a short spoken filler while a tool runs.
`silence_duration_ms=500` risks cutting off a retailer who pauses mid-sentence; M11 tunes it
between 500 and 700 ms on real speech.

**Measured in M11 (LIVE, 2026-12-08)** with the adapters in `backend/app/voice/sarvam.py` and
`tests/live/test_voice_live.py`. Six synthetic retailer utterances (Hindi and English, a Sarvam
voice other than the agent's) were fed at real-time pace with `fast`, 600 ms silence:
- **Speech really ended → final transcript:** p50 807 ms, max 866 ms.
- **Recognition:** 0.76–1.00 character similarity. The lowest were the order sentences, where
  numbers come back written differently.
- **Retailer starts speaking → `vad.speech_start` (barge-in detection):** p50 388–434 ms,
  max 638 ms (10 runs). This is now the largest part of the barge-in stop time. The gateway's
  own stop is about 0 ms after the event.
- **TTS first audio over a spare socket:** p50 156 ms, p95 532 ms (11 replies). A cold socket
  is slower (one 1.6 s opening).
- **Closing a TTS socket can wait for the closing handshake** (the websockets default is 10 s).
  The adapter uses `close_timeout=1`, and the gateway closes cancelled sockets in the
  background.

**Not measured yet:** behaviour on real noisy speech; mu-law at 8 kHz (S3 decides the Exotel
format); `language_code=auto` on code-mixed speech (M11 keeps a fixed code per socket and
reopens it on a language switch, because the `config.update` payload is not in the docs read).

## `language_code=auto` (LIVE, 2026-12-10)

`scripts/probe_sarvam.py --stt-language auto --mode codemix --stream-type fast --silence-ms 600`,
2 runs per language, synthetic sentences spoken by our TTS voices:

| Spoken | Detected (both runs) | End of speech → final, median |
|---|---|---|
| Hindi, English, Tamil, Gujarati, Marathi, Telugu, Kannada, Bengali, Malayalam | its own code (`hi-IN` … `ml-IN`), confidence 1.0 (English 0.99) | 0.87–1.28 s |
| Odia | `or-IN`, 1.0 | 1.17 s |
| Hinglish ("हाँ जी, Parachute के दस boxes भेज दो, और payment next week करूँगा") | `hi-IN`, 1.0 | 0.98 s |

- `language` is a full code (`hi-IN`); `language_confidence` is 0–1. Both come on finals.
- Transcripts are the same as with a fixed code: with `codemix` both write brand names in Latin
  ("Marico", "Parachute"), which alone lowers the character match to 0.77–0.87 against the
  native-script reference. Hindi and Bengali transcripts read back word for word.
- An unsupported value is refused with a fatal `invalid_request` that lists the accepted codes
  (`auto`, `hi-IN`, … and others we do not use).
- **Still not measured:** real voices, noise, very short utterances ("haan", "ok"), and 8 kHz
  phone audio.

The app uses it with `SARVAM_STT_AUTO_LANGUAGE=true`: one STT socket per call, never reopened
on a language switch, and each final's language feeds the LanguageManager as the ASR signal.

## First live browser call (2026-12-09)

- With `mode=transcribe` and `hi-IN`, Sarvam returned Hindi in Devanagari ("हाँ ठीक है, कन्फर्म कर दीजिए")
  and **English speech in Devanagari too** ("हाउ मेनी लैंग्वेजेस कैन यू स्पीक?"). Two consequences:
  - The backend's word lists were romanised only, so no Devanagari yes was recognised and the
    order could not be confirmed. Fixed: Devanagari forms in the sentiment and language lexicons,
    plus spelling folding (nukta, chandrabindu, danda).
  - English was detected as Hindi. Fixed: `mode=codemix`, so English words come back in Latin.
- Interrupting the agent (barge-in) worked.

## Sources (read 2026-12-08)
- https://docs.sarvam.ai/api/getting-started/pricing
- https://docs.sarvam.ai/api-reference/speech-to-text/transcribe/realtime/ws.md
- https://docs.sarvam.ai/api/api-guides-tutorials/speech-to-text/realtime-streaming
- https://docs.sarvam.ai/api/api-guides-tutorials/speech-to-text/overview
- https://docs.sarvam.ai/api-reference-docs/speech-to-text/transcribe (REST, 30 s limit; not used)
- https://docs.sarvam.ai/api-reference/text-to-speech/stream.md
- https://docs.sarvam.ai/api/api-guides-tutorials/text-to-speech/streaming-api/web-socket.md
- https://docs.sarvam.ai/api/api-guides-tutorials/text-to-speech/overview
- https://docs.sarvam.ai/api/api-guides-tutorials/text-to-speech/voices
- https://docs.sarvam.ai/api/api-guides-tutorials/text-to-speech/best-practices
- https://docs.sarvam.ai/api/api-guides-tutorials/models/bulbul
