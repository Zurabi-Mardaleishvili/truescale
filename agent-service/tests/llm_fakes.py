"""A scripted stand-in for AsyncOpenAI's Responses API, returning real SDK Response objects."""

import copy
import json
from types import SimpleNamespace
from typing import Any

from openai.types.responses import Response


def response(
    output: list[dict[str, Any]],
    model: str = "gpt-6-luna",
    status: str = "completed",
    incomplete: str | None = None,
    input_tokens: int = 1000,
    output_tokens: int = 100,
    cached_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> Response:
    """A Response with these output items. `input_tokens` counts all prompt tokens, as the API does."""
    return Response.model_validate({
        "id": "resp_test", "object": "response", "created_at": 0, "model": model, "output": output,
        "parallel_tool_calls": True, "tool_choice": "auto", "tools": [], "status": status,
        "incomplete_details": {"reason": incomplete} if incomplete else None,
        "usage": {
            "input_tokens": input_tokens, "output_tokens": output_tokens, "total_tokens": input_tokens + output_tokens,
            "input_tokens_details": {"cached_tokens": cached_tokens, "cache_write_tokens": cache_write_tokens},
            "output_tokens_details": {"reasoning_tokens": 0},
        },
    })


def text_item(text: str, citations: list[str] = ()) -> dict[str, Any]:
    annotations = [{"type": "url_citation", "url": url, "title": "", "start_index": 0, "end_index": 0} for url in citations]
    return {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": text, "annotations": annotations}]}


def refusal_item(text: str = "I can't help with that.") -> dict[str, Any]:
    return {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
            "content": [{"type": "refusal", "refusal": text}]}


def call_item(data: Any, name: str = "report_dimensions", call_id: str = "call_1") -> dict[str, Any]:
    arguments = data if isinstance(data, str) else json.dumps(data)
    return {"type": "function_call", "id": f"fc_{call_id}", "call_id": call_id, "name": name,
            "arguments": arguments, "status": "completed"}


def search_item(query: str, urls: list[str] = (), item_id: str = "ws_1", status: str = "completed") -> dict[str, Any]:
    action = {"type": "search", "queries": [query], "sources": [{"type": "url", "url": u} for u in urls]}
    return {"type": "web_search_call", "id": item_id, "status": status, "action": action}


def open_item(url: str, item_id: str = "ws_2", status: str = "completed") -> dict[str, Any]:
    return {"type": "web_search_call", "id": item_id, "status": status, "action": {"type": "open_page", "url": url}}


def reasoning_item(item_id: str = "rs_1") -> dict[str, Any]:
    return {"type": "reasoning", "id": item_id, "summary": [], "encrypted_content": "opaque"}


def text_reply(text: str, **kw: Any) -> Response:
    return response([text_item(text)], **kw)


def tool_call(data: Any, name: str = "report_dimensions", call_id: str = "call_1", **kw: Any) -> Response:
    return response([call_item(data, name, call_id)], **kw)


class FakeStream:
    """Like the SDK's AsyncResponseStream: an output_item.done event per item, then the response."""

    def __init__(self, reply: Response | Exception) -> None:
        self._reply = reply

    async def __aenter__(self) -> "FakeStream":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None

    async def __aiter__(self):
        if isinstance(self._reply, Exception):
            raise self._reply
        for index, item in enumerate(self._reply.output):
            yield SimpleNamespace(type="response.output_item.done", output_index=index, item=item)

    async def get_final_response(self) -> Response:
        assert isinstance(self._reply, Response)
        return self._reply


class FakeResponses:
    def __init__(self, replies: list[Response | Exception]) -> None:
        self._replies = list(replies)
        self.requests: list[dict[str, Any]] = []

    def _next(self, params: dict[str, Any]) -> Response | Exception:
        self.requests.append(copy.deepcopy(params))  # later appends to the history don't change what was sent
        return self._replies.pop(0)

    async def create(self, **params: Any) -> Response:
        reply = self._next(params)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def stream(self, **params: Any) -> FakeStream:
        return FakeStream(self._next(params))


class FakeOpenAI:
    def __init__(self, *replies: Response | Exception) -> None:
        self.responses = FakeResponses(list(replies))

    @property
    def requests(self) -> list[dict[str, Any]]:
        return self.responses.requests


def text_answer(text: str, stop: str = "end", model: str = "gpt-6-luna", **kw: Any) -> Response:
    """A structured-output answer: its text, or a refusal ("refusal"), or cut short ("max_tokens")."""
    if stop == "refusal":
        return response([refusal_item()], model=model, **kw)
    if stop == "max_tokens":
        return response([text_item(text)], model=model, status="incomplete", incomplete="max_output_tokens", **kw)
    return response([text_item(text)], model=model, **kw)
