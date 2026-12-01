"""verifier: deterministic rules, the LLM judge where they can't decide, and the computed confidence.

Plan sections 3.4 to 3.6. The rules and the decision are pure functions in
app/verify; this node adds what needs I/O: the judge (only within the
scan's caps and the daily AI budget; without it an undecided question stays
undecided), category norms (one Haiku call per scan picks the category from
the product title, within the same limits; a size outside its norms costs
−0.40 and shows a warning, but never sends the scan back to research), and
the trace.

When it rejected something research can fix (a misquote, a value not in its
quote, a wrong or missing model, a packed size), it writes specific feedback
and sets retry_research, so route_after_verify sends the scan back to
research_agent, at most MAX_RESEARCH_ROUNDS research runs in all. Anything
else, "still missing" and "nothing found" included, goes on to human_confirm
(packed sizes rejected for an earlier round come back, with a warning), and
source_texts is cleared first so page texts never reach the checkpoint
written at the confirmation pause.
"""

from typing import Any

from langgraph.runtime import Runtime

from app.budget.scan import ScanUsage, add_calls, cap_reached, current_usage, remaining_s
from app.graph.context import ScanContext
from app.graph.dims import describe_dims
from app.graph.state import ScanState
from app.llm.claude import CallUsage
from app.observability.trace import StreamWriter, call_metrics, emit, traced
from app.rag.norms import UNKNOWN
from app.tools.urls import domain_of, same_page_key
from app.verify.assess import (
    CandidateCheck,
    actionable,
    Decision,
    apply_packed_verdict,
    apply_variant_verdict,
    check_chosen,
    decide,
    identity_text,
    restore_soft_rejections,
)
from app.verify.judge import PackedQuestion, VariantQuestion, Verdict
from app.verify.rules import CategoryNorm, context_around, identifiers, norms_check, with_article

NODE = "verifier"
MAX_RESEARCH_ROUNDS = 2  # plan 3.6


class _Budget:
    """The scan's Claude usage while the verifier runs; says whether another Claude call may start."""

    def __init__(self, state: ScanState, context: ScanContext) -> None:
        self.usage: ScanUsage = current_usage(state)
        self.caps = context.caps
        self.allowed = state.get("llm_allowed", True)
        self.used = False

    def may_call(self) -> bool:
        return self.allowed and cap_reached(self.usage, self.caps) is None

    def record(self, usage: CallUsage | None) -> None:
        if usage is not None:
            self.usage = add_calls(self.usage, [usage])
            self.used = True


def can_research(state: ScanState, context: ScanContext, usage: ScanUsage) -> bool:
    return (
        context.research is not None
        and state.get("llm_allowed", True)
        and state.get("research_rounds", 0) < MAX_RESEARCH_ROUNDS
        and cap_reached(usage, context.caps) is None
    )


async def _judge_packed(checks: list[CandidateCheck], budget: _Budget, context: ScanContext, writer: StreamWriter,
                        texts: dict[str, str]) -> None:
    """One Haiku question per quote that the rules couldn't place (several sides often share one quote)."""
    groups: dict[tuple[str, str], list[CandidateCheck]] = {}
    for check in checks:
        if check.needs_packed_judge:
            groups.setdefault((check.candidate["source_url"], check.candidate["evidence"]), []).append(check)
    for (url, quote), group in groups.items():
        verdict: Verdict | None = None
        if context.judge is not None and budget.may_call():
            emit(writer, NODE, "tool_call", f"Asking the judge (Haiku): assembled or packed size? “{quote[:60]}”")
            question = PackedQuestion(quote, group[0].candidate.get("field", ""), _context(group[0], texts))
            verdict = await context.judge.packed(question, remaining_s(budget.usage, budget.caps))  # type: ignore[union-attr]
            budget.record(verdict.usage)
            emit(writer, NODE, "tool_result", f"Judge: {verdict.answer} ({verdict.reason})", **call_metrics(verdict.usage))
        for check in group:
            apply_packed_verdict(check, verdict.answer if verdict else None, verdict.reason if verdict else "")


def _context(check: CandidateCheck, texts: dict[str, str]) -> str | None:
    text = texts.get(same_page_key(check.candidate["source_url"]))
    return context_around(check.candidate["evidence"], text) if text else None


async def _judge_variants(checks: list[CandidateCheck], budget: _Budget, context: ScanContext, writer: StreamWriter,
                          state: ScanState, texts: dict[str, str]) -> None:
    """One Sonnet question per external source that names no identifier we could compare."""
    groups: dict[str, list[CandidateCheck]] = {}
    for check in checks:
        if check.needs_variant_judge:
            groups.setdefault(check.candidate["source_url"], []).append(check)
    page = state.get("page") or {}
    for url, group in groups.items():
        verdict: Verdict | None = None
        if context.judge is not None and budget.may_call():
            emit(writer, NODE, "tool_call", f"Asking the judge (Sonnet): is {domain_of(url)} about this exact product?")
            question = VariantQuestion(page.get("name"), dict(state.get("identity") or {}), url,
                                       group[0].candidate["evidence"], identity_text(group[0].candidate, texts))
            verdict = await context.judge.same_variant(question, remaining_s(budget.usage, budget.caps))  # type: ignore[union-attr]
            budget.record(verdict.usage)
            emit(writer, NODE, "tool_result", f"Judge: {verdict.answer} ({verdict.reason})", **call_metrics(verdict.usage))
        else:
            emit(writer, NODE, "decision", f"No judge available for {domain_of(url)} (AI budget or scan limits)")
        for check in group:
            apply_variant_verdict(check, verdict.answer if verdict else None, verdict.reason if verdict else "")


async def _category(state: ScanState, context: ScanContext, budget: _Budget, writer: StreamWriter) -> str | None:
    """The product's category: from an earlier round, or one Haiku call; None when it can't be asked."""
    if (known := state.get("category_id")) is not None:
        return known
    assert context.norms is not None
    title = (state.get("page") or {}).get("name")
    if not title:
        emit(writer, NODE, "decision", "No product title: category unknown, size plausibility not checked")
        return None
    if not budget.may_call():
        emit(writer, NODE, "decision", "No AI budget to classify the product: size plausibility not checked")
        return None
    emit(writer, NODE, "tool_call", f"Classifying the product (Haiku): “{title[:60]}”")
    found = await context.norms.classify(title, remaining_s(budget.usage, budget.caps))
    budget.record(found.usage)
    norm = context.norms.get(found.category_id)
    what = norm.name if norm else f"unknown{f' ({found.reason})' if found.reason else ''}"
    emit(writer, NODE, "tool_result", f"Category: {what}", **call_metrics(found.usage))
    return found.category_id


def _plausibility(writer: StreamWriter, norm: CategoryNorm | None, problems: list[str] | None,
                  category_id: str | None) -> None:
    if norm is not None and not problems:
        emit(writer, NODE, "decision", f"Size is plausible for {with_article(norm.name)}")
    elif norm is None and category_id == UNKNOWN:
        emit(writer, NODE, "decision", "Category unknown: size plausibility not checked")


def _report(writer: StreamWriter, decision: Decision, retry: bool) -> None:
    for what, why in decision.rejected:
        emit(writer, NODE, "warning", f"Rejected {what}: {why}")
    for warning in decision.warnings:
        emit(writer, NODE, "warning", warning[:1].upper() + warning[1:])
    if decision.score is not None and decision.passed:
        s = decision.score
        emit(writer, NODE, "decision",
             f"Passed: {describe_dims(decision.dims)}, confidence {s.value:.2f} ({s.level}): {s.explain()}")  # type: ignore[arg-type]
    elif decision.score is not None:
        emit(writer, NODE, "decision", f"Confidence {decision.score.value:.2f} ({decision.score.level}): {decision.score.explain()}")
    if decision.feedback and retry:
        emit(writer, NODE, "decision", f"Sending back to research: {decision.feedback}")
    elif decision.feedback:
        emit(writer, NODE, "decision", f"Not passed: {decision.feedback} You'll check and fill in the dimensions.")


@traced(NODE, "Checking the dimensions")
async def verifier(state: ScanState, runtime: Runtime[ScanContext]) -> dict[str, Any]:
    writer, context = runtime.stream_writer, runtime.context
    texts = dict(state.get("source_texts") or {})
    page = state.get("page") or {}
    store_url = page.get("url") or state["url"]
    candidates = list(state.get("candidates") or [])
    dims, missing = state.get("dims"), state.get("missing") or []
    budget = _Budget(state, context)

    ids = identifiers(state.get("identity") or {}, page.get("name"))
    checks = check_chosen(candidates, texts, ids, store_url)
    await _judge_packed(checks, budget, context, writer, texts)
    await _judge_variants(checks, budget, context, writer, state, texts)

    # Back to research only for something specific it can fix (plan 3.6, at most 2 rounds);
    # "still missing" or "nothing found" goes straight to the confirm form.
    retry = actionable(checks, True) and can_research(state, context, budget.usage)
    if not retry and (restored := restore_soft_rejections(candidates)) is not None:
        candidates, dims, missing = restored.candidates, restored.dims, restored.missing
        kinds = " or ".join(restored.kinds)
        emit(writer, NODE, "decision", f"No more research: using the {kinds} size the source gave, with a warning")
        done = {k.index for k in checks}
        checks += [k for k in check_chosen(candidates, texts, ids, store_url) if k.index not in done]

    norm_problems, category_id = None, state.get("category_id")
    if context.norms is None:
        emit(writer, NODE, "decision", "No category norms yet: size plausibility not checked")
    elif dims:
        category_id = await _category(state, context, budget, writer)
        norm = context.norms.get(category_id)
        norm_problems = norms_check(dims, norm)
        _plausibility(writer, norm, norm_problems, category_id)

    decision = decide(candidates, dims, missing, checks, retry, norm_problems, len(state.get("size_options") or []))
    _report(writer, decision, retry)

    update: dict[str, Any] = {
        "candidates": decision.candidates,
        "dims": decision.dims,
        "missing": decision.missing or ([] if decision.dims else ["shape"]),
        "confidence": decision.score.value if decision.score else None,
        "confidence_level": decision.score.level if decision.score else None,
        "verifier_feedback": decision.feedback,
        "retry_research": retry,
    }
    if category_id is not None:
        update["category_id"] = category_id
    if not retry:
        update["source_texts"] = {}  # never in the checkpoint at the confirmation pause
    if budget.used:
        update["usage"] = budget.usage
    return update
