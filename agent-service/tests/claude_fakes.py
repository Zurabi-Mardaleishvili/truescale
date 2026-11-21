"""A scripted stand-in for AsyncAnthropic, returning real SDK Message objects."""

import copy
from types import SimpleNamespace
from typing import Any

from anthropic.types import Message


def message(
    content: list[dict[str, Any]],
    stop_reason: str = "tool_use",
    model: str = "claude-haiku-5-5",
    **usage: Any,
) -> Message:
    return Message.model_validate({
        "id": "msg_test", "type": "message", "role": "assistant", "model": model,
        "content": content, "stop_reason": stop_reason, "stop_sequence": None,
        "usage": {"input_tokens": 1000, "output_tokens": 100, **usage},
    })


def tool_call(data: dict[str, Any], name: str = "report_dimensions", block_id: str = "toolu_1", **usage: Any) -> Message:
    return message([{"type": "tool_use", "id": block_id, "name": name, "input": data}], **usage)


class FakeStream:
    """Like the SDK's AsyncMessageStream: a content_block_stop event per block, then the message."""

    def __init__(self, reply: Message | Exception) -> None:
        self._reply = reply

    async def __aenter__(self) -> "FakeStream":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None

    async def __aiter__(self):
        if isinstance(self._reply, Exception):
            raise self._reply
        for index, block in enumerate(self._reply.content):
            yield SimpleNamespace(type="content_block_stop", index=index, content_block=block)

    async def get_final_message(self) -> Message:
        assert isinstance(self._reply, Message)
        return self._reply


class FakeMessages:
    def __init__(self, replies: list[Message | Exception]) -> None:
        self._replies = list(replies)
        self.requests: list[dict[str, Any]] = []

    def _next(self, params: dict[str, Any]) -> Message | Exception:
        self.requests.append(copy.deepcopy(params))  # later appends to the history don't change what was sent
        return self._replies.pop(0)

    async def create(self, **params: Any) -> Message:
        reply = self._next(params)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def stream(self, **params: Any) -> FakeStream:
        return FakeStream(self._next(params))



class FakeAnthropic:
    def __init__(self, *replies: Message | Exception) -> None:
        self.messages = FakeMessages(list(replies))

    @property
    def requests(self) -> list[dict[str, Any]]:
        return self.messages.requests
