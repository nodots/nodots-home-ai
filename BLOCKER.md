# BLOCKER: V1 (#12) — `assist_pipeline/run` cannot request WAV; `tts-end` is always `audio/mpeg`

**Bucket:** blocked on a decision
**Kind:** human-decision
**Reference:** nodots/nodots-home-ai#12 (Verifier restatement, positive run); home-assistant/core tag 2026.9.3, commit 6de5eb18cd4502f94af44cfff3a02250d88716ed
**Owner:** coordinator (Ken may overrule)
**Un-blocks when:** #12's restatement is amended to a WAV path HA 2026.9.3 can produce over the WebSocket API, or to an MP3 assertion with a sanctioned decoder, and the ruling is recorded in #1's Decisions log

## What was needed, and why

The restatement requires `assist_pipeline/run` with `tts_audio_output: "wav"`,
a `tts-end` whose `tts_output.mime_type` is `audio/wav`, and `GET <tts url>`
returning WAV bytes that are resampled and transcribed. #12 states: "if the
running HA cannot honour it, that is a `BLOCKER.md`, since this host has no MP3
decoder". HA 2026.9.3 cannot honour it over the WebSocket API.

Source, `homeassistant/components/` at 6de5eb18:

- `assist_pipeline/websocket_api.py:66-81`: the `assist_pipeline/run` schema
  accepts only `type`, `start_stage`, `end_stage`, `input`, `pipeline`,
  `conversation_id`, `device_id`, `timeout` (plus `id`). The base schema is
  built without `ALLOW_EXTRA` (`websocket_api/messages.py:36`,
  `websocket_api/decorators.py:153-158`), so any other top-level key is
  rejected.
- `assist_pipeline/websocket_api.py:103-111`: the `stt` start stage's `input`
  reads `sample_rate` and `wake_word_phrase` only; nothing else in `input` is
  read (`:155-216`).
- `assist_pipeline/websocket_api.py:224-237`: `PipelineRun(...)` is built
  without `tts_audio_output`, so it stays at its default `None`
  (`assist_pipeline/pipeline.py:556`).
- `assist_pipeline/pipeline.py:1419-1439`: with `tts_audio_output` `None`, no
  `preferred_format` is set; Piper's entity has `_attr_default_options = {}`
  (`wyoming/tts.py:54`).
- `tts/__init__.py:107`, `:883-889`: the stream's extension defaults to
  `_DEFAULT_FORMAT = "mp3"`, and `content_type` to `audio/mpeg`.
- `assist_pipeline/pipeline.py:1475-1483`: `tts-end` carries
  `tts_output.{media_id, token, url, mime_type}`; `mime_type` is that stream's
  `content_type`. The field exists; its value can only be `audio/mpeg` here.
- `tts/__init__.py:1321-1350`: `/api/tts_proxy/{token}` looks up the stream by
  its exact token (which ends `.mp3`); there is no per-request format choice.

Live, HA 2026.9.3 on this host, 2026-09-25 (read-only probe, `intent` → `tts`,
text "what time is it", preferred pipeline):

- top-level `tts_audio_output: "wav"` → `result` `success: false`,
  `invalid_format`, "not a valid option at 'tts_audio_output'. Got 'wav'";
- `tts_audio_output` inside `input` → accepted and ignored; `tts-end`
  `url` `/api/tts_proxy/<token>.mp3`, `mime_type` `audio/mpeg`;
- no option → same, `audio/mpeg`.

So three restatement assertions cannot hold: the run cannot request WAV;
`tts-end` `mime_type` cannot be `audio/wav`; `GET <tts url>` returns MP3,
which `helpers.audio.read_wav` (stdlib `wave`) cannot read and this host
cannot decode (`ffmpeg`, `mpg123`, `sox`, `lame` all absent).

The rest of the restatement is not in question: `stt-end`, `intent-end`
(`response_type`, `speech_slots`, `speech.plain.speech`), `run-end`, the
`error` event, `runner_data.stt_binary_handler_id` with one-byte-prefixed
binary frames and an empty-frame terminator (`websocket_api.py:170-196,
231-234`), and `pipeline-not-found` for an unknown id (`websocket_api.py:131-140`)
all match the source.

No test was written or committed; the gate has not been run; the stack was not
restarted. No assertion was weakened or substituted.

## Alternatives searched

- Send `tts_audio_output` in the run message — rejected at top level
  (`invalid_format`), ignored inside `input` (source and live, above).
- Fetch the same stream as WAV — the proxy serves one stream per token and the
  token's format is fixed at creation (`tts/__init__.py:883-889, 1321-1350`).
- Decode the MP3 on the host — no decoder on the host; the stdlib has none;
  adding one is a `requirements.txt` change (H0.1-owned, forbidden here).
- Decode the MP3 with `ffmpeg` inside the `homeassistant` container
  (`/usr/bin/ffmpeg`, 8.1.2, present) via `docker exec` — would make
  "GET returns bytes → transcribe" hold, but `mime_type` would still be
  `audio/mpeg`, and the gate would then assert something other than the
  restatement. Not taken without a ruling.
- Request WAV separately via `tts/get_url` or `/api/tts_get_url` with
  `preferred_format: wav` for the reply text — not the pipeline's own TTS
  output; a substitute answer. Not taken.
- Other callers that set `PipelineRun.tts_audio_output` (satellite and ESPHome
  paths) — not reachable through `assist_pipeline/run` over the WebSocket API,
  which is what the gate proves.

## The ask

V1-wav: How should the positive run's TTS leg be asserted on HA 2026.9.3, given
`assist_pipeline/run` cannot request WAV?
(a) keep the run as is (no `tts_audio_output`), assert `tts-end` `mime_type ==
"audio/mpeg"` and `url` ending `.mp3`, `GET` returns > 1 KB with an MP3 frame
sync / ID3 header, and decode it to WAV with `docker exec homeassistant ffmpeg`
(read-only use of the running container) before resampling and transcribing;
(b) as (a) but decode with a host decoder added by a new package that owns
`requirements.txt` (e.g. a pure-Python MP3 decoder), then V1 re-dispatches;
(c) drop the TTS → STT re-transcription and assert only `mime_type
audio/mpeg` and bytes > 1 KB (weaker: does not prove the answer is speech);
(d) something else.
: recommend (a) — it keeps every existing assertion's strength, changes only
the format the source forces, needs no new dependency, and the decoder is the
same `ffmpeg` HA itself uses for this conversion (`tts/__init__.py:315-351`)
: decide-by V1 re-dispatch
: cost-of-waiting V1 (#12) cannot pass, so H3.1 (#16) and V3 (#17) stay blocked
