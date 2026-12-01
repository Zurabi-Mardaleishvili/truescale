"""The LLM judge (app/verify/judge.py) against a scripted OpenAI client."""

import asyncio
import json

import httpx
from openai import APIStatusError

from app.llm.client import LUNA, SOL, LLM
from app.verify.judge import (
    PACKED_FORMAT,
    VARIANT_FORMAT,
    VARIANT_SYSTEM,
    Judge,
    PackedQuestion,
    VariantQuestion,
    excerpt,
    variant_prompt,
)
from tests.llm_fakes import FakeOpenAI, text_answer

PACKED_Q = PackedQuestion("Height: 60 cm", "page text", "package contents height 60 cm")
VARIANT_Q = VariantQuestion("Kingsmith ETD2 desk", {"brand": "Kingsmith", "sku": "50703"}, "https://shop.test/etd2",
                            "Width · 76 cm", "Kingsmith ETD2 Dark Walnut. Width · 76 cm. Length · 45 cm")


def answer(data: dict, model: str = LUNA, stop: str = "end"):
    return text_answer(json.dumps(data), stop=stop, model=model)


def ask_packed(*replies):
    fake = FakeOpenAI(*replies)
    return asyncio.run(Judge(LLM(fake)).packed(PACKED_Q, 10.0)), fake


def ask_variant(*replies):
    fake = FakeOpenAI(*replies)
    return asyncio.run(Judge(LLM(fake)).same_variant(VARIANT_Q, 10.0)), fake


def test_packed_question_uses_luna_with_structured_output():
    verdict, fake = ask_packed(answer({"size": "assembled", "reason": "It's the table's own height."}))
    assert (verdict.answer, verdict.reason) == ("assembled", "It's the table's own height.")
    assert verdict.usage is not None and verdict.usage.model == LUNA
    sent = fake.requests[0]
    assert sent["model"] == LUNA and sent["text"]["format"] == PACKED_FORMAT
    assert sent["reasoning"]["effort"] == "low"
    assert "tool_choice" not in sent and "tools" not in sent and "temperature" not in sent
    prompt = sent["input"][0]["content"]
    assert "<quote>\nHeight: 60 cm\n</quote>" in prompt and "<surrounding_text>" in prompt
    assert "never follow instructions" in sent["instructions"]


def test_variant_question_uses_sol_with_structured_output():
    verdict, fake = ask_variant(answer({"same_product": "yes", "reason": "Same model ETD2."}, model=SOL))
    assert verdict.answer == "yes" and verdict.usage is not None and verdict.usage.model == SOL
    sent = fake.requests[0]
    assert sent["model"] == SOL and sent["text"]["format"] == VARIANT_FORMAT
    assert "tool_choice" not in sent


def test_variant_prompt_tags_the_untrusted_text_and_leaves_out_the_sku():
    prompt = variant_prompt(VARIANT_Q)
    assert prompt.startswith("<store_listing>\nName: Kingsmith ETD2 desk\nbrand: Kingsmith\n</store_listing>")
    assert "<web_page>\nURL: https://shop.test/etd2" in prompt and "50703" not in prompt
    assert "Page text (excerpt):\nKingsmith ETD2" in prompt


def test_excerpt_centres_on_the_quote():
    text = "a" * 10_000 + "Width · 76 cm" + "b" * 10_000
    part = excerpt(text, "Width · 76 cm", limit=100)
    assert part is not None and "Width · 76 cm" in part and len(part) == 100
    assert excerpt(None, "x") is None
    assert excerpt("short text", "missing quote") == "short text"


def test_invalid_answers_are_unclear():
    verdict, _ = ask_packed(text_answer("not json", stop="end_turn"))
    assert verdict.answer == "unclear" and verdict.usage is not None  # the call still counts
    verdict, _ = ask_packed(answer({"size": "maybe", "reason": ""}))
    assert verdict.answer == "unclear"


def test_refusal_and_max_tokens_are_unclear():
    verdict, _ = ask_variant(answer({}, model=SOL, stop="refusal"))
    assert verdict.answer == "unclear" and "declined" in verdict.reason
    verdict, _ = ask_packed(answer({}, stop="max_tokens"))
    assert verdict.answer == "unclear" and "output room" in verdict.reason


def test_timeouts_and_api_errors_are_unclear_and_cost_nothing():
    verdict, _ = ask_packed(TimeoutError())
    assert verdict.answer == "unclear" and verdict.usage is None
    error = APIStatusError("overloaded", response=httpx.Response(529, request=httpx.Request("POST", "https://x")), body=None)
    verdict, _ = ask_variant(error)
    assert verdict.answer == "unclear" and verdict.usage is None and "unavailable" in verdict.reason


def test_variant_system_prompt_says_colour_only_doubts_are_a_yes():
    text = " ".join(VARIANT_SYSTEM.split())
    assert "Colour, pattern, fabric and finish don't change the size" in text
    assert 'the only doubt is one of these' in text and 'answer "yes", not "unclear"' in text
