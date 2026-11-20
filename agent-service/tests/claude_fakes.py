"""A scripted stand-in for AsyncAnthropic, returning real SDK Message objects."""

import copy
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


class FakeMessages:
    def __init__(self, replies: list[Message | Exception]) -> None:
        self._replies = list(replies)
        self.requests: list[dict[str, Any]] = []

    async def create(self, **params: Any) -> Message:
        self.requests.append(copy.deepcopy(params))
        reply = self._replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class FakeAnthropic:
    def __init__(self, *replies: Message | Exception) -> None:
        self.messages = FakeMessages(list(replies))

    @property
    def requests(self) -> list[dict[str, Any]]:
        return self.messages.requests
