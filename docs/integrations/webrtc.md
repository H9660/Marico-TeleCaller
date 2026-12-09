# Contract note: browser WebRTC with Pipecat SmallWebRTC (spike S4)

**Scope:** the browser media transport of the Voice Gateway (M11, ADR-017, plan §5.1): microphone
audio in, speaker audio out, and an immediate stop of queued playback for barge-in. Pipecat is
used **as a transport only**. Its LLM, STT, TTS and agent features are not used (§5.1
guardrails). LiveKit, the other D-16 option, has not been spiked (see "Decision needed").

Written from Pipecat's official docs and from the source of the pinned release, read on
2026-12-08 (sources at the end). Items marked **SOURCE** come from the code, not the docs.
**UNCONFIRMED** items appear in neither. **LIVE** items were checked with the spike in
`scripts/spike_webrtc/` (results in "Measured").

## Package
- `pipecat-ai[webrtc]==1.18.0` (released 2026-12-05). BSD-2-Clause. Python 3.11–3.14.
- The `webrtc` extra pulls in `aiortc` 1.17.2 (WebRTC, Opus), `av` 19.0.2 (PyAV), `numpy` and
  `opencv-python-headless`. Pipecat 2.0 will drop OpenCV from this extra.
- **LIVE, Windows dev machine: it does not run natively.** Smart App Control blocks two
  compiled modules: `pylibsrtp._binding` (SRTP media encryption, which aiortc needs) and
  `pipecat_resampler._resampler` (imported by `pipecat.audio.utils`). Neither has a pure-Python
  fallback, unlike SQLAlchemy. `numpy`, `av` and `cv2` load. The docs say nothing about
  Windows. On Linux (Docker) every import works.
- **LIVE:** the WSL Ubuntu on this machine currently has no network interface (only `lo`), so
  WSL is not a usable dev path either until its mirrored networking is fixed (owner's choice).

## Signalling (browser offer → server), in our FastAPI process
- `SmallWebRTCRequestHandler` (in `pipecat.transports.smallwebrtc.request_handler`) is mounted
  on our own FastAPI app, in the same process and event loop. **LIVE.**
  - `POST /api/offer`, body `SmallWebRTCRequest`: `sdp`, `type`, and the optional `pc_id`,
    `restart_pc` and `request_data`.
  - The response is the answer `{"sdp", "type", "pc_id"}`.
  - The handler calls our callback with a `SmallWebRTCConnection`, and we start the pipeline in
    a background task.
  - `PATCH /api/offer`, body `SmallWebRTCPatchRequest`, carries trickle ICE as
    `{pc_id, candidates: [{candidate, sdp_mid, sdp_mline_index}]}`. It isn't needed when the
    browser sends its offer after ICE gathering completes (what the spike does). **LIVE.**
- Under the handler, `SmallWebRTCConnection(ice_servers=None, connection_timeout_secs=60)`,
  `await initialize(sdp, type)` and `get_answer()`. With no ICE servers configured, the server
  offers only its host addresses. **SOURCE.**
- **Browser rules** (SOURCE; LIVE with a plain `RTCPeerConnection` page, no Pipecat JS SDK):
  - **The audio transceiver must be the first one.** The server forces transceivers 0 and 1 to
    `sendrecv`.
  - **Data channel:** the browser creates it. Any label works.
    - JSON messages with `type` other than `"signalling"` reach `on_app_message`.
    - Messages are held until the transport has connected.
  - **Keepalive:** once the browser sends a `ping...` string, it must keep sending one at least
    every 3 s. Otherwise `is_connected()` turns false and output stops. The spike pings every
    second.
  - The official JS client is `@pipecat-ai/client-js` with `@pipecat-ai/small-webrtc-transport`.
    It is optional. It needs a bundler, which our static demo page doesn't have.
- **SOURCE:** `PipelineWorker` inserts an `RTVIProcessor` (Pipecat's own client protocol) at
  the start of every pipeline. Our plain page ignores it, and it carries no business logic.

## Audio frames
- `TransportParams(audio_in_enabled=True, audio_out_enabled=True, audio_in_sample_rate=16000,
  audio_out_sample_rate=16000)`. The defaults would be 16 kHz in and 24 kHz out.
- **Input:** `InputAudioRawFrame(audio, sample_rate, num_channels)`. PCM16 mono at the
  configured rate, resampled from Opus 48 kHz by the transport in 20 ms frames (SOURCE). This
  is the Sarvam STT input format (`linear16`, 16 kHz, S2) with no further conversion.
  Input frames are system frames: an interruption never drops them.
- **Output:** `OutputAudioRawFrame(audio=pcm16, sample_rate, num_channels=1)`.
  - A frame at another rate is resampled to the output rate (SOURCE).
  - Audio goes out in chunks of `audio_out_10ms_chunks` × 10 ms (default 4).
  - Each chunk is written only after the previous one has been sent (SOURCE), so the
    WebRTC track holds at most about one chunk.
  - Silence is inserted when nothing is queued (`audio_out_auto_silence=True`).
- **Our code sees only frames:** a `FrameProcessor` between `transport.input()` and
  `transport.output()`.
  - It overrides `process_frame(frame, direction)`, calls `super().process_frame` first, and
    must push every frame on.
  - It runs as `PipelineWorker(Pipeline([...]), params=PipelineParams(...))` inside a
    `WorkerRunner(handle_sigint=False)`.
  - The docs' older names `PipelineTask` and `PipelineRunner` are deprecated aliases.
  - This processor is where M11's `BrowserTransport` would hand frames to our gateway.

## Stopping playback (barge-in, ADR-013)
- `await worker.queue_frame(InterruptionWorkerFrame())` from outside the pipeline. A processor
  inside can push an `InterruptionFrame` directly.
- The output transport then resets its audio queue and drops the partly filled chunk. Only
  frames marked uninterruptible survive. It also emits "bot stopped speaking" (SOURCE). What
  is still in flight is at most about one 40 ms chunk on the track, plus the network and the
  browser's jitter buffer.
- `CancelFrame` stops the whole pipeline; it is for hang-up, not barge-in.
- What was actually heard is our gateway's job (playback position), not Pipecat's (ADR-013).

## Events
- On the transport:
  - `on_client_connected(transport, connection)`;
  - `on_client_disconnected(transport, connection)`, which does not fire when the server
    closes the connection;
  - `on_app_message(transport, message, sender)`.
- On the connection (SOURCE): `connected`, `disconnected`, `closed`, `failed`, `track-started`
  and `track-ended`.

## ICE, STUN and TURN
- Docs: no STUN or TURN is needed on the same network. STUN is needed across networks, TURN
  under strict NAT, and TURN is recommended in production. Browsers allow the microphone
  only on HTTPS or localhost.
- **LIVE, Docker Desktop on Windows: a direct connection fails.**
  - aiortc offers only the container address (172.x), which Windows can't reach.
  - Chrome hides its own addresses behind mDNS `.local` names, which the container can't resolve.
  - aiortc binds random UDP ports (aioice has no port-range option), so published ports can't
    help.
- **LIVE, fix: a TURN relay (coturn) in the same compose project**, published on
  `localhost:3478` (TCP and UDP). The browser uses `iceTransportPolicy: "relay"`, and coturn
  reaches the app container on the compose network. Connection time was 147–297 ms. The spike's
  `docker-compose.yml` has the working configuration.
- The same TURN server is what a demo over the internet needs anyway. TURN credentials must
  not be hard-coded outside the spike.
- **M11 live calls (2026-12-09): the browser-to-relay path is flaky on Docker Desktop.**
  - From Chrome, UDP to the relay worked, then stalled for minutes. TCP stalled at another
    moment while UDP worked. A STUN probe from the host answered on both throughout.
  - Fix: the app offers `turn:127.0.0.1:3478` over **both** UDP and TCP, and the call page sends
    its offer as soon as the first relay candidate is known (no trickle). It shows an error if
    none arrives in 5 s, or if the call is not connected in 20 s, instead of "Connecting…".
  - `127.0.0.1` rather than `localhost` avoids the IPv6 address that `localhost` may resolve to.
    That this is the cause is a guess, not measured.

## Measured (LIVE, 2026-12-08)
**Setup:**
- Chrome driven by Playwright → TURN (coturn, localhost) → Pipecat 1.18.0 in Docker Desktop
  (Linux) on the Windows dev machine.
- The audio was a synthetic 1 kHz beep generated in the page (no microphone), timed with
  the browser's audio clock.
- Echo means the server sends input audio straight back.
- Timing covers browser capture, Opus, the relay both ways, the server, the jitter buffer and
  playout.

| Measure | TURN/TCP (n) | TURN/UDP (n) |
|---|---|---|
| Echo round trip, beep out → beep heard back | p50 455, min 319, max 567 ms (12) | p50 417 (30); p50 353, 335–476 ms (30) |
| Server only: input onset → output onset (echo) | — | 78–142 ms, mostly about 135 (30) |
| "play" message → first audio heard | p50 253 ms (5) | p50 307, p95 952 (15); p50 299, 216–400 ms (5) |
| "stop" message → silence | p50 216, max 699 ms (5) | p50 309, p95 821 (15); p50 323, 211–421 ms (5) |

- **Stop target (500 ms, M11):** met in 22 of 25 runs. The misses (571, 699 and 821 ms) came
  with an equally slow "play" in the same run, so the delay was in the data-channel message
  and the downlink, not in the interruption. In the real gateway, barge-in is decided on the
  server from incoming audio, so the data-channel leg disappears.
- **The echo's server share includes a backlog specific to the echo test.** Input and output
  run on two clocks with continuous audio, so a queue builds. The fastest beep took 37 ms. TTS
  output comes in bursts, so this backlog shouldn't form.
- **10 ms output chunks were worse,** with a server p50 of 166 ms and a round trip of 479 ms
  over 30 beeps. Keep the default of 4.
- **CPU:** one call used 20–24% of one core in the container (Opus and resampling in Python).
  coturn used about 2%. This is a capacity limit for the browser path: about 4 calls per core.
  The phone path (Exotel) doesn't use it.
- **Not measured:** a real microphone and speakers (the page's "Talk" button does this for a
  person), a path without the relay, and a network other than localhost.

## Decision needed (D-16)
- **Pipecat meets the in-process requirement.** Signalling and media run inside our FastAPI
  process, with no media server (ADR-010). We see only PCM frames and an interruption call
  (§5.1).
- **The cost is dev setup.** It can't run natively on this Windows machine, so voice work runs
  in Docker with a TURN relay, or in WSL once its networking works.
- LiveKit would need a LiveKit server (Cloud or self-hosted) plus its Python SDK, which ships a
  native library that Smart App Control may also block (UNCONFIRMED; not tested).
- Recommendation: adopt Pipecat for D-16 and amend ADR-017 once the owner agrees.

## Sources (read 2026-12-08)
- https://docs.pipecat.ai/server/services/transport/small-webrtc
- https://docs.pipecat.ai/api-reference/server/services/transport/transport-params.md
- https://docs.pipecat.ai/api-reference/server/frames/system-frames.md
- https://docs.pipecat.ai/pipecat/fundamentals/custom-frame-processor.md
- https://docs.pipecat.ai/api-reference/server/pipeline/pipeline-params.md
- https://docs.pipecat.ai/api-reference/client/js/transports/small-webrtc.md
- https://pypi.org/project/pipecat-ai/
- https://github.com/pipecat-ai/pipecat/blob/main/examples/transports/transports-small-webrtc.py
- https://github.com/pipecat-ai/pipecat-examples/blob/main/p2p-webrtc/voice-agent/server.py
- Source of pipecat-ai 1.18.0: `transports/smallwebrtc/{connection,transport,request_handler}.py`,
  `transports/base_output.py`, `frames/frames.py`, `pipeline/worker.py`, `workers/runner.py`
