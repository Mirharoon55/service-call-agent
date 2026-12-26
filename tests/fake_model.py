"""A stand-in for the model. It plays a script, so every test runs offline, free and always the same."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace as NS


class FakeModel:
    """script: one entry per model call. A list of texts and (tool, input) pairs, or an exception, or {'stop':…}."""

    def __init__(self, *script, delay: float = 0):
        self.script, self.delay, self.requests, self.closed = list(script), delay, [], 0
        self.messages = self

    def stream(self, **request):
        self.requests.append({**request, "messages": [dict(m) for m in request["messages"]]})
        step = self.script.pop(0)
        return _Stream(self, step)


class _Stream:
    def __init__(self, model, step):
        self.model, self.step = model, step

    async def __aenter__(self):
        if isinstance(self.step, Exception) and not isinstance(self.step, ValueError):
            raise self.step
        return self

    async def __aexit__(self, *_):
        self.model.closed += 1

    async def __aiter__(self):
        if isinstance(self.step, ValueError):
            raise self.step
        for part in self._parts():
            if isinstance(part, str):
                for word in part.split(" "):
                    await asyncio.sleep(self.model.delay)
                    yield NS(type="text", text=word + " ")

    def _parts(self):
        return self.step["parts"] if isinstance(self.step, dict) else self.step

    async def get_final_message(self):
        content = []
        for i, part in enumerate(self._parts()):
            if isinstance(part, str):
                content.append(NS(type="text", text=part))
            else:
                content.append(NS(type="tool_use", id=f"t{len(self.model.requests)}_{i}", name=part[0], input=part[1]))
        used_tool = any(c.type == "tool_use" for c in content)
        stop = self.step["stop"] if isinstance(self.step, dict) else "tool_use" if used_tool else "end_turn"
        return NS(content=content, stop_reason=stop)
