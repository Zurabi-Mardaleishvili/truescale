"""The dimension drawing reader (app/llm/diagram.py) and the agent's tool around it (app/tools/diagram_tool.py)."""

import asyncio
import base64
import io
import json
from typing import Any

import httpx
import pytest
from anthropic import APIStatusError
from PIL import Image

from app.llm.claude import SONNET, CallUsage, Claude
from app.llm.diagram import (
    ANSWER_SCHEMA,
    LONG_EDGE_PX,
    SYSTEM_PROMPT,
    DiagramAnswer,
    DiagramError,
    DiagramReading,
    DiagramUsageError,
    download_image,
    prepare_image,
    read_dimension_diagram,
    to_reading,
)
from app.safety.ssrf import BlockedURL
from app.tools.diagram_tool import MAX_READS, READ_DIAGRAM_TOOL, DiagramTool, format_reading
from app.tools.safe_fetch import BytesResult, FetchError
from app.verify.rules import quote_in_source
from tests.claude_fakes import FakeAnthropic, message

IMAGE = "https://cdn.shop.test/files/desk-dimensions.png"
STORE = "https://shop.test/products/desk"
PRODUCT = "Name: Acme W-100 desk\nBrand: Acme\nModel: W-100"


def png(width: int, height: int, mode: str = "RGB", color: Any = (240, 240, 240)) -> bytes:
    buffer = io.BytesIO()
    Image.new(mode, (width, height), color).save(buffer, format="PNG")
    return buffer.getvalue()


def dim(label: str, axis: str, value: float, unit: str = "mm") -> dict[str, Any]:
    return {"label": label, "axis": axis, "value": value, "unit": unit}


def answer(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "is_drawing": True, "shape": "box",
        "dimensions": [dim("W 1200", "width", 1200), dim("D 600", "depth", 600), dim("H 750", "height", 750),
                       dim("680", "other", 680)],
        "unit_note": "All dimensions in mm", "product_text": "W-100", "several_variants": False, "note": "",
    }
    base.update(changes)
    return base


def reply(data: dict[str, Any] | str, stop_reason: str = "end_turn") -> Any:
    text = data if isinstance(data, str) else json.dumps(data)
    return message([{"type": "text", "text": text}], stop_reason=stop_reason, model=SONNET, input_tokens=2500, output_tokens=300)


def fake_fetch(body: bytes = b"", status: int = 200, content_type: str = "image/png", error: Exception | None = None):
    seen: list[tuple[str, int]] = []

    async def fetch(url: str, client: httpx.AsyncClient, max_bytes: int) -> BytesResult:
        seen.append((url, max_bytes))
        if error is not None:
            raise error
        return BytesResult(url=url, status=status, content_type=content_type, body=body)

    fetch.seen = seen  # type: ignore[attr-defined]
    return fetch


def read(fake: FakeAnthropic, fetch=None, **kwargs: Any) -> DiagramReading:
    async def main() -> DiagramReading:
        async with httpx.AsyncClient() as client:
            return await read_dimension_diagram(Claude(fake), IMAGE, PRODUCT, 30.0, client=client,
                                                fetch=fetch or fake_fetch(png(2400, 1600)), **kwargs)

    return asyncio.run(main())


# --- the image -------------------------------------------------------------------------------------


def test_a_large_image_is_downscaled_to_the_long_edge():
    jpeg, size = prepare_image(png(3000, 2000))
    assert size == (LONG_EDGE_PX, 1000)
    with Image.open(io.BytesIO(jpeg)) as image:
        assert image.format == "JPEG" and image.size == (LONG_EDGE_PX, 1000)


def test_a_small_image_is_not_enlarged():
    assert prepare_image(png(800, 600))[1] == (800, 600)


def test_transparency_becomes_white_not_black():
    jpeg, _ = prepare_image(png(400, 400, "RGBA", (0, 0, 0, 0)))  # a line drawing's transparent background
    with Image.open(io.BytesIO(jpeg)) as image:
        assert min(image.getpixel((200, 200))) > 245


def test_tiny_and_broken_images_are_refused():
    with pytest.raises(DiagramError, match="too small"):
        prepare_image(png(150, 100))
    with pytest.raises(DiagramError, match="not an image"):
        prepare_image(b"<svg xmlns='http://www.w3.org/2000/svg'/>")


@pytest.mark.parametrize("fetch, reason", [
    (fake_fetch(error=BlockedURL("private")), "not allowed"),
    (fake_fetch(error=FetchError("The file is larger than 10 MB.")), "larger than 10 MB"),
    (fake_fetch(png(800, 600), status=404), "HTTP 404"),
    (fake_fetch(b"<html>", content_type="text/html"), "not an image"),
])
def test_download_failures_are_diagram_errors(fetch, reason):
    async def main():
        async with httpx.AsyncClient() as client:
            await download_image(IMAGE, client, fetch)

    with pytest.raises(DiagramError, match=reason):
        asyncio.run(main())


# --- the answer -------------------------------------------------------------------------------------


def test_schema_and_pydantic_model_have_the_same_fields():
    assert set(ANSWER_SCHEMA["required"]) == set(DiagramAnswer.model_fields)
    assert ANSWER_SCHEMA["additionalProperties"] is False
    assert ANSWER_SCHEMA["properties"]["dimensions"]["items"]["additionalProperties"] is False


def test_reading_converts_to_mm_and_keeps_overall_sizes_only():
    reading = to_reading(IMAGE, DiagramAnswer.model_validate(answer(dimensions=[
        dim("Ø 45 cm", "diameter", 45, "cm"), dim("H: 85 cm", "height", 85, "cm"), dim("seat 46", "other", 46, "cm"),
    ], shape="cylinder")))
    assert [(c["axis"], c["value_mm"], c["unit"]) for c in reading.candidates] == [("diameter", 450.0, "cm"), ("height", 850.0, "cm")]
    assert all(c["method"] == "diagram" and c["source_url"] == IMAGE and not c["chosen"] for c in reading.candidates)
    assert reading.shape == "cylinder" and reading.evidence == "Ø 45 cm; H: 85 cm"


def test_the_evidence_is_a_contiguous_quote_of_the_printed_text():
    reading = to_reading(IMAGE, DiagramAnswer.model_validate(answer()))
    assert reading.text.splitlines() == ["W 1200", "D 600", "H 750", "680", "All dimensions in mm", "W-100"]
    assert reading.evidence == "W 1200; D 600; H 750"
    assert quote_in_source(reading.evidence, reading.text)
    assert all(c["evidence"] == reading.evidence for c in reading.candidates)
    assert reading.unit_printed


def test_a_value_that_is_not_the_printed_number_is_dropped():
    reading = to_reading(IMAGE, DiagramAnswer.model_validate(answer(dimensions=[
        dim("W 120", "width", 1200, "mm"),  # converted by the model: not what is printed
        dim("H 750", "height", 750), dim("H 760", "height", 760),  # the second height is ignored
    ])))
    assert [(c["axis"], c["value_mm"]) for c in reading.candidates] == [("height", 750.0)]
    assert reading.dropped == ["W 120"]


def test_one_label_can_hold_every_size():
    reading = to_reading(IMAGE, DiagramAnswer.model_validate(answer(dimensions=[
        dim("120 x 60 x 75 cm", "width", 120, "cm"), dim("120 x 60 x 75 cm", "depth", 60, "cm"),
        dim("120 x 60 x 75 cm", "height", 75, "cm"),
    ])))
    assert reading.evidence == "120 x 60 x 75 cm" and len(reading.candidates) == 3


def test_an_ordinary_photo_gives_no_candidates():
    reading = to_reading(IMAGE, DiagramAnswer.model_validate(answer(is_drawing=False, dimensions=[], unit_note="")))
    assert not reading.is_drawing and reading.candidates == [] and reading.evidence == ""


# --- one read ----------------------------------------------------------------------------------------


def test_the_request_sends_a_downscaled_jpeg_to_sonnet_with_the_schema():
    fake = FakeAnthropic(reply(answer()))
    fetch = fake_fetch(png(3000, 1500))
    reading = read(fake, fetch)
    sent = fake.requests[0]
    assert sent["model"] == SONNET and "temperature" not in sent and "tool_choice" not in sent
    assert sent["output_config"]["format"] == {"type": "json_schema", "schema": ANSWER_SCHEMA}
    assert sent["system"][0]["text"] == SYSTEM_PROMPT
    image, text = sent["messages"][0]["content"]
    assert image["source"]["media_type"] == "image/jpeg"
    with Image.open(io.BytesIO(base64.b64decode(image["source"]["data"]))) as sent_image:
        assert sent_image.size == (LONG_EDGE_PX, 750)
    assert "Acme W-100 desk" in text["text"]
    assert fetch.seen[0][0] == IMAGE  # type: ignore[attr-defined]
    assert [c["value_mm"] for c in reading.candidates] == [1200.0, 600.0, 750.0]
    assert reading.usage is not None and reading.usage.model == SONNET and reading.usage.cost_usd > 0


@pytest.mark.parametrize("bad", [reply("not json"), reply(answer(), stop_reason="refusal"),
                                 reply({"is_drawing": True}), reply(answer(), stop_reason="max_tokens")])
def test_a_billed_call_without_a_valid_answer_carries_its_usage(bad):
    with pytest.raises(DiagramUsageError) as caught:
        read(FakeAnthropic(bad))
    assert caught.value.usage.model == SONNET


def test_an_api_error_is_a_diagram_error():
    error = APIStatusError("overloaded", response=httpx.Response(529, request=httpx.Request("POST", "https://x")), body=None)
    with pytest.raises(DiagramError, match="unavailable"):
        read(FakeAnthropic(error))


def test_a_failed_download_makes_no_claude_call():
    fake = FakeAnthropic()
    with pytest.raises(DiagramError):
        read(fake, fake_fetch(error=BlockedURL("private")))
    assert fake.requests == []


# --- the agent's tool ---------------------------------------------------------------------------------


USAGE = CallUsage(SONNET, input_tokens=2500, output_tokens=300, cost_usd=0.008, duration_ms=4000)


def reading_for(url: str, **changes: Any) -> DiagramReading:
    return to_reading(url, DiagramAnswer.model_validate(answer(**changes)), USAGE)


class FakeReader:
    def __init__(self, error: DiagramError | None = None) -> None:
        self.calls: list[tuple[str, str | None, float]] = []
        self.error = error

    async def __call__(self, url: str, product: str | None, timeout_s: float) -> DiagramReading:
        self.calls.append((url, product, timeout_s))
        if self.error is not None:
            raise self.error
        return reading_for(url)


def call(tool: DiagramTool, url: str, texts: dict[str, str] | None = None):
    return asyncio.run(tool(url, PRODUCT, texts or {}, 30.0))


def test_tool_is_strict_and_takes_only_an_image_url():
    schema = READ_DIAGRAM_TOOL["input_schema"]
    assert READ_DIAGRAM_TOOL["strict"] is True and schema["additionalProperties"] is False
    assert schema["required"] == ["image_url"]


def test_the_store_photos_may_be_read_and_their_page_is_the_store():
    reader = FakeReader()
    tool = DiagramTool.for_scan(reader, [IMAGE], STORE)
    result = call(tool, IMAGE)
    assert not result.output.is_error and result.reading is not None
    assert reader.calls == [(IMAGE, PRODUCT, 30.0)]
    assert tool.pages == {IMAGE: STORE}
    assert "W 1200; D 600; H 750" in result.output.content


def test_an_image_printed_in_a_read_page_may_be_read():
    maker_image = "https://maker.test/img/w100-drawing.jpg"
    tool = DiagramTool.for_scan(FakeReader(), [], STORE)
    result = call(tool, maker_image, {"https://maker.test/w-100": f"W-100 specs ![drawing]({maker_image})"})
    assert not result.output.is_error and tool.pages == {maker_image: "https://maker.test/w-100"}


@pytest.mark.parametrize("url", ["https://evil.test/x.png", "http://cdn.shop.test/files/desk-dimensions.png",
                                 "https://169.254.169.254/latest"])
def test_other_images_are_refused_without_a_read(url):
    reader = FakeReader()
    result = call(DiagramTool.for_scan(reader, [IMAGE], STORE), url)
    assert result.output.is_error and reader.calls == []


def test_an_image_is_read_once_per_run():
    reader = FakeReader()
    tool = DiagramTool.for_scan(reader, [IMAGE], STORE)
    call(tool, IMAGE)
    again = call(tool, IMAGE)
    assert len(reader.calls) == 1 and again.output.content.startswith("(You read this image already.)")


def test_reads_are_capped_per_scan_across_rounds():
    images = [f"https://cdn.shop.test/{n}.png" for n in range(MAX_READS + 1)]
    reader = FakeReader()
    tool = DiagramTool.for_scan(reader, images, STORE, read_before=1)
    outputs = [call(tool, u).output for u in images[:MAX_READS]]
    assert [o.is_error for o in outputs] == [False] * (MAX_READS - 1) + [True]
    assert len(reader.calls) == MAX_READS - 1


def test_a_reader_error_is_a_tool_error_with_its_billed_usage():
    tool = DiagramTool.for_scan(FakeReader(DiagramUsageError("the image reader's answer was not valid", USAGE)), [IMAGE], STORE)
    result = call(tool, IMAGE)
    assert result.output.is_error and "not valid" in result.output.content and result.error_usage == USAGE


def test_the_result_text_warns_about_assumed_units_and_variants():
    text = format_reading(reading_for(IMAGE, unit_note="", several_variants=True))
    assert "No unit is printed" in text and "\"uncertain\"" in text
    assert "not a dimension drawing" in format_reading(reading_for(IMAGE, is_drawing=False, dimensions=[]))
