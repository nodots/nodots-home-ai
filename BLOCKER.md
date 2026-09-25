# BLOCKER: H1.3 — "what time is it" returns action_done, not query_answer, on HA 2026.9.3

**Bucket:** blocked on a decision
**Kind:** human-decision
**Reference:** #10, acceptance criterion `test_ha_pipeline.py::test_text_conversation_answers_time`; epic #1 V1 criterion (same `query_answer` assertion)
**Owner:** the coordinator
**Un-blocks when:** the coordinator records a ruling on the criterion in #10 (and the epic's decisions log), stating the response_type the test must assert

## What was needed, and why

Criterion: `POST /api/conversation/process {"text": "what time is it"}` returns
`response.response_type == "query_answer"` and `speech.plain.speech` containing a digit.
The package brief says: if HA 2026.9.3 returns anything else, do not weaken the
assertion; stop and file this.

Measured on the running HA 2026.9.3 (2026-09-25, before any pipeline change;
`/api/conversation/process` uses the default agent and is independent of the
pipeline this package creates):

```
POST /api/conversation/process {"text": "what time is it"}
{"response": {"speech": {"plain": {"speech": "5:50 PM", "extra_data": null}}, "card": {}, "language": "en", "response_type": "action_done", "speech_slots": {"time": "17:50:33.628904"}, "data": {"success": [], "failed": []}}, "conversation_id": "01M3DFMMTVRW2J8HJQK19DER17", "continue_conversation": false}

POST /api/conversation/process {"text": "turn on the kitchen light"}
{"response": {"speech": {"plain": {"speech": "Sorry, I am not aware of any light in the Kitchen area", "extra_data": null}}, "card": {}, "language": "en", "response_type": "error", "data": {"code": "no_valid_targets"}}, "conversation_id": "01M3DFMMX342PA1MKBBF3ESW49", "continue_conversation": false}
```

The speech contains a digit ("5:50 PM"); the response_type is `action_done`.

Source, `home-assistant/core` tag `2026.9.3` (commit `6de5eb18cd4502f94af44cfff3a02250d88716ed`):

- `homeassistant/components/intent/__init__.py:490-500`: `GetCurrentTimeIntentHandler`
  (`HassGetCurrentTime`) calls `intent_obj.create_response()` and
  `async_set_speech_slots({"time": ...})`; it never sets `response_type`.
- `homeassistant/helpers/intent.py:1379`: `IntentResponse.__init__` sets
  `self.response_type = IntentResponseType.ACTION_DONE`.
- `homeassistant/components/intent/__init__.py`: `QUERY_ANSWER` is set only at
  lines 355 (`GetStateIntentHandler`), 602 and 624 (`GetTemperatureIntent`).
  `GetCurrentDateIntentHandler` (line 477) has the same shape as the time handler.

So the criterion is unsatisfiable on this HA version by construction, not by
configuration. The current-time intent exists and answers correctly; only the
response_type in the plan is wrong.

## Alternatives searched

- Assert `action_done` instead — changes the criterion; that is the weakening the brief forbids without a ruling.
- Accept `query_answer` or `action_done` — weaker than either exact value; same objection.
- Rephrase the query to hit an intent that returns `query_answer` ("what is the date", etc.) — `HassGetCurrentDate` also defaults to `action_done` (source line 477); `GetState`/`GetTemperature` need entities that do not exist and are not "what time is it".
- Configure HA or add a custom sentence/intent so the time answer becomes `query_answer` — outside this package's lane (`allowedPaths` is two files) and alters HA state beyond the `Local` pipeline.
- Target a different agent (Ollama) — H3.x scope, and the criterion names the built-in agent.

## The ask

H1.3-time: Which response_type must `test_text_conversation_answers_time` assert for "what time is it" on HA 2026.9.3? Options: (a) exactly `action_done` plus a digit in speech, plus an explicit guard that it is not `error` and that `speech_slots.time` is present (the source-verified shape of a successful `HassGetCurrentTime`); (b) keep `query_answer` and pin a different HA version; (c) drop the criterion : recommend (a), and amend V1's identical `query_answer` assertion the same way : decide-by before H1.3 resumes : cost-of-waiting H1.3 (#10) and V1, which depends on the `Local` pipeline.

## State of the package when stopped

No script and no test written; no HA state changed (no pipeline created, preferred pipeline unchanged). Source verification of the pipeline commands is recorded in the cell HANDOFF.md.
