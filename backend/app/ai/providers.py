"""AI provider interface + deterministic demo provider.

A provider only *produces* replies. It never touches the database or the document: every reply
goes through `service.deliver_reply`, which applies the same checks whatever the provider is.
To add a real model, implement `AIProvider.run` (call the API, then `await deliver(reply)`) and
register it in PROVIDERS; a matter must also list it in `ai_allowed_providers`.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from dataclasses import dataclass
from typing import Awaitable, Callable

from ..config import settings

SCENARIOS = ["NORMAL", "DELAYED_RESULT", "DUPLICATE_RESULT", "CANCELLED", "RETRY_OLD_REPLY", "ACCESS_REMOVED",
             "CONTEXT_REMOVED", "FAILED"]
HOLD_SECONDS = 600  # held demo replies are released by the user ("Deliver reply now") or after this


@dataclass
class RewriteInput:
    request_id: str
    attempt_no: int
    instruction: str
    selection: str
    paragraph: str
    context: list[dict]  # [{title, body}] — only this matter's active context items
    scenario: str


@dataclass
class Reply:
    reply_id: str
    text: str


class ProviderError(Exception):
    pass


Deliver = Callable[[Reply], Awaitable[None]]
Progress = Callable[[int], Awaitable[None]]


class AIProvider:
    name = "base"
    sends_data_off_device = True

    async def run(self, inp: RewriteInput, deliver: Deliver, progress: Progress, release: asyncio.Event) -> None:
        raise NotImplementedError


def _prepared_replies() -> dict[str, str]:
    path = settings.sample_data_dir / "ai_cases.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        ex = data.get("example") or {}
        return {ex["selection"]: ex["proposed_text"]} if ex.get("selection") else {}
    except Exception:
        return {}


_RULES = [
    (r"\bshall not exceed\b", "is limited to"),
    (r"\baggregate\b", "total"),
    (r"\btakes effect on\b", "becomes effective on"),
    (r"\bshall protect\b", "must protect"),
    (r"\bis permitted only for\b", "is allowed only for"),
    (r"\bprior to\b", "before"),
    (r"\bin the event that\b", "if"),
    (r"\bshall\b", "must"),
]


def demo_rewrite(selection: str, instruction: str) -> str:
    """Deterministic 'clearer wording': prepared reply if one matches, else plain-language rules.
    Amounts, dates and numbers are never altered (they are copied through unchanged)."""
    prepared = _prepared_replies()
    if selection in prepared:
        return prepared[selection]
    out = selection
    for pat, rep in _RULES:
        out = re.sub(pat, rep, out)
    out = re.sub(r"\s+", " ", out).strip()
    if out == selection.strip():
        out = "In plain terms: " + out[0].lower() + out[1:] if out else out
    return out


class DemoAIProvider(AIProvider):
    """Prepared replies with scripted *timing* per scenario. It does not decide outcomes: the
    checks in service.deliver_reply do, exactly as they would for a real model."""

    name = "demo"
    sends_data_off_device = False

    async def run(self, inp: RewriteInput, deliver: Deliver, progress: Progress, release: asyncio.Event) -> None:
        text = demo_rewrite(inp.selection, inp.instruction)
        rid = "demo-" + hashlib.sha256(f"{inp.request_id}:{inp.attempt_no}:{text}".encode()).hexdigest()[:16]
        reply = Reply(reply_id=rid, text=text)
        s = inp.scenario

        async def work(seconds: float = 1.2):
            for pct in (10, 35, 60, 85):
                await progress(pct)
                await asyncio.sleep(seconds / 4)

        async def hold():
            await progress(50)
            try:
                await asyncio.wait_for(release.wait(), timeout=HOLD_SECONDS)
            except asyncio.TimeoutError:
                pass

        if s == "NORMAL":
            await work()
            await deliver(reply)
        elif s == "DUPLICATE_RESULT":
            await work()
            await deliver(reply)
            await asyncio.sleep(0.4)
            await deliver(reply)  # the same reply arrives again
        elif s in ("DELAYED_RESULT", "CANCELLED", "ACCESS_REMOVED", "CONTEXT_REMOVED"):
            await hold()  # reply is late; the user changes something meanwhile, then releases it
            await deliver(reply)
        elif s == "RETRY_OLD_REPLY":
            if inp.attempt_no == 1:
                await hold()  # attempt 1 hangs; its reply arrives after attempt 2 has started
                await deliver(reply)
            else:
                await work()
                await deliver(reply)
        elif s == "FAILED":
            await work(0.6)
            if inp.attempt_no == 1:
                raise ProviderError("The AI service returned an error (demo: simulated HTTP 503).")
            await deliver(reply)
        else:
            raise ProviderError(f"Unknown demo scenario {s}")


PROVIDERS: dict[str, AIProvider] = {"demo": DemoAIProvider()}
