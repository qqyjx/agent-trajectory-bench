"""Unified trajectory format: run -> step. See docs/infra/trajectory_schema.md."""
from __future__ import annotations

import json
import re
from typing import Any, Iterable, Optional

ROLES = ("system", "user", "assistant", "tool")
KINDS = ("message", "tool_call", "observation")

RUN_FIELDS = ("run_id", "source", "agent_type", "framework", "model", "task_id",
              "resolved", "reward", "status", "meta_json", "steps")
STEP_FIELDS = ("step_idx", "role", "kind", "text", "tool_name", "tool_args")


def clean(s: Optional[str]) -> Optional[str]:
    """No NUL characters (PostgreSQL text cannot hold them) and no lone surrogates."""
    if s is None:
        return None
    if "\x00" in s:
        s = s.replace("\x00", "")
    try:
        s.encode("utf-8")
    except UnicodeEncodeError:
        s = s.encode("utf-8", "replace").decode("utf-8")
    return s


def dumps(o: Any) -> str:
    """Stable JSON text."""
    return json.dumps(o, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def text_of(content: Any) -> Optional[str]:
    """Plain text of an OpenAI-style `content` (string, list of parts, or None)."""
    if content is None:
        return None
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for p in content:
            if isinstance(p, dict):
                if p.get("type") in (None, "text") and p.get("text") is not None:
                    parts.append(str(p["text"]))
                elif p.get("type") not in (None, "text"):
                    parts.append("[%s]" % p.get("type"))
            elif p is not None:
                parts.append(str(p))
        return "\n".join(parts)
    return dumps(content)


class StepBuilder:
    """Collect steps of one run with contiguous indexes."""

    def __init__(self) -> None:
        self.steps: list[dict] = []

    def add(self, role: str, kind: str, text: Optional[str] = None, tool_name: Optional[str] = None,
            tool_args: Optional[str] = None) -> None:
        assert role in ROLES and kind in KINDS, (role, kind)
        self.steps.append({"step_idx": len(self.steps), "role": role, "kind": kind, "text": clean(text),
                           "tool_name": clean(tool_name), "tool_args": clean(tool_args)})


def make_run(*, run_id: str, source: str, agent_type: str, framework: str, model: Optional[str],
             task_id: Optional[str], resolved: Optional[bool], reward: Optional[float],
             status: Optional[str], meta: dict, steps: list[dict]) -> dict:
    return {"run_id": run_id, "source": source, "agent_type": agent_type, "framework": framework,
            "model": clean(model), "task_id": clean(task_id),
            "resolved": None if resolved is None else int(bool(resolved)),
            "reward": None if reward is None else float(reward),
            "status": clean(status), "meta_json": clean(dumps(meta)), "steps": steps}


def openai_messages_to_steps(messages: Iterable[dict]) -> list[dict]:
    """OpenAI chat messages (with tool_calls and tool results) -> steps."""
    sb = StepBuilder()
    for m in messages:
        role = m.get("role")
        text = text_of(m.get("content"))
        if role in ("system", "user"):
            sb.add(role, "message", text)
        elif role == "assistant":
            if text:
                sb.add("assistant", "message", text)
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                args = fn.get("arguments")
                sb.add("assistant", "tool_call", None, fn.get("name"),
                       args if isinstance(args, str) or args is None else dumps(args))
            if not text and not m.get("tool_calls"):
                sb.add("assistant", "message", text or "")
        elif role == "tool":
            sb.add("tool", "observation", text, m.get("name"))
        else:  # unknown role: keep the content as a user message
            sb.add("user", "message", text)
    return sb.steps


_BLOCK = re.compile(r"```[a-zA-Z]*\n(.*?)```", re.S)


def command_of_ai_text(text: str) -> tuple[Optional[str], Optional[str]]:
    """First fenced block of a SWE-agent style reply -> (command word, rest)."""
    m = _BLOCK.search(text or "")
    if not m:
        return None, None
    body = m.group(1).strip()
    if not body:
        return None, None
    word, _, rest = body.partition(" ")
    word = word.split("\n", 1)[0]
    return word, body[len(word):].strip() or None
