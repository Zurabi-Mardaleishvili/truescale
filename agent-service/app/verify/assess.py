"""The verifier's decision, as pure functions (plan sections 3.4 to 3.6).

check_candidate() runs the rules on one chosen candidate and says which judge
questions are left. The node asks the judge, records the verdicts on the
checks, and decide() turns everything into the outcome: which candidates are
rejected (and why), the new dims, the computed confidence, the warnings, and
specific feedback for the research agent.

Hard problems always reject a candidate: a quote that isn't in its source
text, a value that isn't a number of its quote, an external source that
doesn't name the product's identifier, or a source the judge says is another
product or can't confirm. A packed size is rejected only while research can
still look for the assembled size; otherwise it stays, with a warning.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from app.graph.dims import assemble_dims
from app.graph.state import Candidate, Dims
from app.tools.urls import domain_of, same_page_key
from app.verify.confidence import Base, Score, score, source_base
from app.verify.rules import (
    Conflict,
    IdentifierCheck,
    PackedCheck,
    context_around,
    conflicts,
    conversion,
    corroborated,
    identifier_check,
    is_external,
    packed_check,
    quote_in_source,
)

PACKED_REASON = "it looks like the packed size"
QUOTED_METHODS = frozenset({"llm", "research"})  # an AI copied the quote; regex and structured data can't misquote
MAX_QUOTE_SHOWN = 60

Identifier = IdentifierCheck | Literal["n/a", "judged_same", "judged_other", "unconfirmed"]


def _short(text: str, limit: int = MAX_QUOTE_SHOWN) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


@dataclass
class CandidateCheck:
    """The rules' findings on one chosen candidate (and, after the judge, its verdicts)."""

    index: int  # in the state's candidates
    candidate: Candidate
    external: bool
    packed: PackedCheck
    identifier: Identifier
    problems: list[str] = field(default_factory=list)  # hard: the candidate is rejected

    @property
    def needs_packed_judge(self) -> bool:
        return not self.packed.decided

    @property
    def needs_variant_judge(self) -> bool:
        return self.identifier == "unknown"

    @property
    def base(self) -> Base:
        c = self.candidate
        ident = self.identifier if self.identifier in ("match", "judged_same") else None
        return source_base(c["method"], self.external, c.get("source_kind"), ident)  # type: ignore[arg-type]


def check_candidate(index: int, c: Candidate, texts: Mapping[str, str], ids: Sequence[str], store_url: str) -> CandidateCheck:
    text = texts.get(same_page_key(c["source_url"]))
    quoted = c["method"] in QUOTED_METHODS
    problems = []
    if quoted and text is not None and not quote_in_source(c["evidence"], text):
        problems.append(f"the quote “{_short(c['evidence'])}” is not in the text of {c['source_url']}")
    if conversion(c["value_mm"], c["evidence"], c.get("unit")) == "mismatch":
        problems.append(f"{c['axis']} {c['value_mm']:g} mm is not a number of its quote “{_short(c['evidence'])}”")
    context = context_around(c["evidence"], text) if quoted and text else None
    external = is_external(c, store_url)
    identifier: Identifier = identifier_check(ids, c["source_url"], c["evidence"], text) if external else "n/a"
    if identifier == "missing":
        names = ", ".join(ids[:3])
        problems.append(f"{domain_of(c['source_url'])} doesn't name this product's model ({names})")
    return CandidateCheck(index, c, external, packed_check(c, context), identifier, problems)


def check_chosen(candidates: Sequence[Candidate], texts: Mapping[str, str], ids: Sequence[str], store_url: str) -> list[CandidateCheck]:
    return [check_candidate(i, c, texts, ids, store_url) for i, c in enumerate(candidates)
            if c.get("chosen") and not c.get("rejected")]


# --- judge verdicts ------------------------------------------------------------------------------


def apply_packed_verdict(check: CandidateCheck, answer: str | None, reason: str = "") -> None:
    """The judge's assembled/packed answer (None: no judge was available, still unclear)."""
    word = check.packed.word
    if answer == "assembled":
        check.packed = PackedCheck("assembled", word)
    elif answer == "packed":
        check.packed = PackedCheck("packed", word or reason)
    else:
        check.packed = PackedCheck("unclear", word)


def apply_variant_verdict(check: CandidateCheck, answer: str | None, reason: str = "") -> None:
    """The judge's same-product answer. Anything but "yes" means the candidate isn't used."""
    domain = domain_of(check.candidate["source_url"])
    if answer == "yes":
        check.identifier = "judged_same"
    elif answer == "no":
        check.identifier = "judged_other"
        check.problems.append(f"{domain} describes a different product or variant ({_short(reason, 120)})")
    else:
        check.identifier = "unconfirmed"
        check.problems.append(f"couldn't confirm that {domain} describes this exact product")


def actionable(checks: Sequence[CandidateCheck], can_research: bool) -> bool:
    """Did the rules or the judge reject something research can fix? A misquote, a value not in its
    quote, a wrong or missing model, or (while research can still look) a packed size."""
    return any(k.problems for k in checks) or (can_research and any(k.packed.kind == "packed" for k in checks))


def restore_packed(candidates: Sequence[Candidate]) -> tuple[list[Candidate], Dims | None, list[str]] | None:
    """Once research can't look again, bring back packed sizes rejected only so it would look.

    They fill only axes nothing else gives, and go through the rules again
    (as packed sizes they get a warning). None when there was nothing to restore.
    """
    out = [dict(c) for c in candidates]
    taken = {c["axis"] for c in out if c.get("chosen")}
    restored = False
    for c in out:
        if str(c.get("rejected", "")).startswith(PACKED_REASON) and c["axis"] not in taken:
            del c["rejected"]
            c["chosen"] = True
            taken.add(c["axis"])
            restored = True
    if not restored:
        return None
    dims, missing = assemble_dims({c["axis"]: c["value_mm"] for c in out if c.get("chosen")})
    return out, dims, missing  # type: ignore[return-value]


# --- the decision -----------------------------------------------------------------------------


@dataclass
class Decision:
    candidates: list[Candidate]
    dims: Dims | None
    missing: list[str]
    score: Score | None  # None unless the dims are complete
    feedback: str | None  # for the research agent; None when the check passed
    rejected: list[tuple[str, str]]  # (what, why) for the trace
    warnings: list[str]
    conflicts: list[Conflict]

    @property
    def passed(self) -> bool:
        return self.feedback is None


def _what(c: Candidate) -> str:
    return f"{c['axis']} {c['value_mm']:g} mm from {domain_of(c['source_url'])}"


def decide(
    candidates: Sequence[Candidate],
    dims: Dims | None,
    missing: Sequence[str],
    checks: Sequence[CandidateCheck],
    can_research: bool,
    norm_problems: Sequence[str] | None = None,
) -> Decision:
    out = [dict(c) for c in candidates]
    rejected: list[tuple[str, str]] = []
    warnings: list[str] = []
    feedback: list[str] = []
    for check in checks:
        c = out[check.index]
        reason = check.problems[0] if check.problems else None
        if reason is None and check.packed.kind == "packed" and can_research:
            reason = f"{PACKED_REASON} (“{check.packed.word}”)"
        if reason is not None:
            c.update(chosen=False, rejected=reason)
            rejected.append((_what(c), reason))  # type: ignore[arg-type]
            feedback.append(f"Rejected {_what(c)}: {reason}.")  # type: ignore[arg-type]
        elif check.packed.warning:
            note = "may be the packed size" if check.packed.kind == "packed" else "may be the packed size (unclear)"
            c["warning"] = f"{note} (“{check.packed.word}”)"
            warnings.append(f"{_what(c)} {c['warning']}")  # type: ignore[arg-type]

    if rejected:
        values = {c["axis"]: c["value_mm"] for c in out if c.get("chosen")}
        dims, missing = assemble_dims(values)
    found_conflicts = conflicts(out)  # type: ignore[arg-type]
    warnings += [f"{conflict.describe()}" for conflict in found_conflicts]

    complete = bool(dims) and not missing
    result_score = None
    if complete:
        kept = [k for k in checks if not out[k.index].get("rejected")]
        chosen_url = kept[0].candidate["source_url"] if kept else ""
        result_score = score(
            [k.base for k in kept],
            agreed=corroborated(dims, chosen_url, out),  # type: ignore[arg-type]
            warned=bool(warnings),
            outside_norms=bool(norm_problems),
        )
    if not dims:
        feedback.append("No dimensions found yet: look for the manufacturer's specification sheet or a "
                        "retailer page that names the model number or GTIN.")
    elif missing:
        gaps = ", ".join(m.removesuffix("_mm") for m in missing)
        feedback.append(f"Still missing: {gaps}.")
    return Decision(
        candidates=out,  # type: ignore[arg-type]
        dims=dims,
        missing=list(missing),
        score=result_score,
        feedback=" ".join(feedback) or None,
        rejected=rejected,
        warnings=warnings + [f"outside category norms: {p}" for p in norm_problems or []],
        conflicts=found_conflicts,
    )
