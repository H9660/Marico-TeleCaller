"""The model fallback of the LanguageManager (ADR-015): which language a turn is in.

The language module asks only for a turn its deterministic signals cannot settle (ambiguous
or code-mixed) and only when a change of language is possible, so most turns never reach
the model. Any failure or unusable answer means "no signal": the call stays in its language.
"""

import json
import re
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

from app.agent.llm import LLM, Message, Reply
from app.language.detect import Detection

PROMPT = """You identify the main language of one sentence a shop owner said on a phone call \
in India. Romanised Hindi (Hinglish) counts as Hindi. Product and brand names do not count. \
If two languages are mixed and neither clearly dominates, answer MIXED.
Answer with JSON only: {"language": "<one of the candidates, or MIXED>", "confidence": <0 to 1>}"""

_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="lang")


class LLMLanguageClassifier:
    def __init__(self, llm: LLM, *, timeout_seconds: float = 3.0) -> None:
        self._llm = llm
        self._timeout = timeout_seconds

    def __call__(self, text: str, candidates: tuple[str, ...]) -> Detection | None:
        messages = [
            Message("system", PROMPT),
            Message("user", f"Candidates: {', '.join(candidates)}\nSentence: {text}"),
        ]
        future = _EXECUTOR.submit(self._llm.next_step, messages, [])
        try:
            step = future.result(timeout=self._timeout)
        except FutureTimeout:
            future.cancel()
            return None
        except Exception:  # noqa: BLE001 - an optional signal: any failure is "no signal"
            return None
        if not isinstance(step, Reply):
            return None
        match = re.search(r"\{.*\}", step.text, re.DOTALL)
        try:
            answer = json.loads(match.group(0)) if match else {}
            if not isinstance(answer, dict):
                return None
            confidence = float(answer.get("confidence", 0))
        except (json.JSONDecodeError, TypeError, ValueError):
            return None
        language = answer.get("language")
        if language not in candidates:
            return None  # MIXED, or something that was not offered
        return Detection(language, confidence, candidates)
