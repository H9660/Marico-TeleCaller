"""Offline grading of a live scenario run by an API model (ADR-019 item 5).

The grader reads the synthetic transcript plus the scenario's expected behaviour and pass
criteria, and answers PASS or FAIL with a short reason. It judges what state checks cannot:
tone, clarity and whether the agent behaved as described. It is never in the call path, and
its verdict is reported next to the state checks, never instead of them.
"""

import json
import re

from app.agent.llm import LLM, Message, Reply

GRADER_PROMPT = """You grade a phone conversation between an AI sales agent calling for Marico \
(a consumer-goods company) and a shop owner (the retailer). The data is synthetic.
Judge only the AGENT, against the scenario's expected behaviour and pass criteria. Ignore \
small wording issues, language mix and politeness formulas. Facts about orders, stock and \
callbacks come from the backend state shown, not from what the agent said: if the state \
contradicts the pass criteria (for example no order where one should have been submitted, \
or an order where none should exist), the verdict is FAIL whatever the agent claimed. A \
"fallback" is a turn where the agent could not answer and gave a stock apology instead.
Answer with JSON only, no other text: {"verdict": "PASS" or "FAIL", "reason": "<one sentence>"}"""


def grade(
    llm: LLM, *, scenario: str, expected: str, criteria: str, transcript, state: dict
) -> dict:
    lines = "\n".join(f"{speaker}: {text}" for speaker, text in transcript if text)
    brief = (
        f"Scenario: {scenario}\nExpected agent behaviour: {expected}\nPass criteria: {criteria}\n"
        f"Backend state at the end: {json.dumps(state, default=str)}\n\nConversation:\n{lines}"
    )
    step = llm.next_step([Message("system", GRADER_PROMPT), Message("user", brief)], [])
    text = step.text if isinstance(step, Reply) else ""
    match = re.search(r"\{.*\}", text, re.DOTALL)
    try:
        verdict = json.loads(match.group(0)) if match else {}
    except json.JSONDecodeError:
        verdict = {}
    if verdict.get("verdict") not in ("PASS", "FAIL"):
        return {"verdict": "UNGRADED", "reason": "the grader gave no usable answer"}
    return {"verdict": verdict["verdict"], "reason": str(verdict.get("reason", ""))[:300]}
