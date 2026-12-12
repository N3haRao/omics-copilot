"""Claude as a structured-answer model, with the same interface as the open-weight client (chat_json).

Used where the user picks Claude in the chat panel for a task the open-weight model does by default (setup assistants,
grounded questions about results). The answer is forced into the task's JSON schema through a single tool, so every
check that runs on the open-weight model's answers runs on Claude's too.
"""
from __future__ import annotations

import os

from .. import secrets_store
from .base import LLMError, LLMUnavailable


class ClaudeJSON:
    def __init__(self, model: str | None = None) -> None:
        from ..chat.model import DEFAULT_MODEL
        self.model_id = model or os.environ.get("CHAT_MODEL", DEFAULT_MODEL)
        self.name = f"claude:{self.model_id}"

    def _client(self):
        import anthropic
        key, source = secrets_store.get_key()
        if not (key or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
            raise LLMUnavailable("No Claude API key yet: add one on the Settings page to use Claude.")
        # a saved key is passed in directly and never placed in os.environ
        return anthropic.Anthropic(max_retries=2, timeout=180, api_key=key if source in ("keychain", "file") else None)

    def chat_json(self, system: str, user: str, schema: dict, max_tokens: int | None = None) -> dict:
        import anthropic
        client = self._client()
        try:
            r = client.messages.create(
                model=self.model_id, max_tokens=max(1024, (max_tokens or 2000) * 2), system=system,
                messages=[{"role": "user", "content": user}],
                tools=[{"name": "answer", "description": "Give the answer in exactly this structure.", "input_schema": schema}],
                tool_choice={"type": "tool", "name": "answer"})
        except anthropic.APIError as e:
            raise LLMUnavailable(f"Claude could not be reached ({type(e).__name__}).") from e
        for b in r.content:
            if getattr(b, "type", "") == "tool_use":
                return dict(b.input)
        raise LLMError("Claude returned no structured answer.")

    def status(self) -> dict:
        from ..chat.model import configured
        c = configured()
        return {"available": bool(c.get("configured")), "model": self.name, "detail": c.get("detail", "")}
