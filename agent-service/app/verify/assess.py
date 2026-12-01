"""The verifier's decision, as pure functions (plan sections 3.4 to 3.6).

check_candidate() runs the rules on one chosen candidate and says which judge
questions are left. The node asks the judge, records the verdicts on the
checks, and decide() turns everything into the outcome: which candidates are
rejected (and why), the new dims, the computed confidence, the warnings, and
specific feedback for the research agent.

Hard problems always reject a candidate: a quote that isn't in its source
text, a value that isn't a number of its quote, an external source that
doesn't name the product's identifier, or a source the judge says is another
product or can't confirm. A size read from a dimension drawing is checked the
same way, against the text printed on the drawing (and, for the model, the
page it is on); a drawing that prints no unit gets a warning. A packed size is rejected only while research can
still look for the assembled size; otherwise it stays, with a warning.

A source the judge couldn't confirm (and nothing else wrong with it) never
sends the scan back to research: there is nothing specific to fix. Its
values are marked `to_check`, so the confirm form offers them to the user.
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
    ExtendedCheck,
    extended_check,
    is_extended,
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
    site_url,
    unit_assumed,
)

PACKED_REASON = "it looks like the packed size"
EXTENDED_REASON = "it looks like the extended size"
SOFT_REASONS = {PACKED_REASON: "packed", EXTENDED_REASON: "extended"}  # rejected only so research would look
QUOTED_METHODS = frozenset({"llm", "research", "diagram"})  # an AI copied the quote; regex and structured data can't misquote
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
    extended: ExtendedCheck = field(default_factory=lambda: ExtendedCheck("none"))
    unit_assumed: bool = False  # a drawing that prints no unit: the reader assumed one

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


def identity_text(c: Mapping[str, object], texts: Mapping[str, str]) -> str | None:
    """The text that may name the product: the source's, plus for a drawing the page it is on."""
    parts = [texts.get(same_page_key(str(c["source_url"])))]
    if c.get("method") == "diagram" and c.get("page_url"):
        parts.append(texts.get(same_page_key(site_url(c))))
    known = [p for p in parts if p is not None]
    return "\n\n".join(known) if known else None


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
    identifier: Identifier = identifier_check(ids, c["source_url"], c["evidence"], identity_text(c, texts)) if external else "n/a"
    if identifier == "missing":
        names = ", ".join(ids[:3])
        problems.append(f"{domain_of(c['source_url'])} doesn't name this product's model ({names})")
    return CandidateCheck(index, c, external, packed_check(c, context), identifier, problems, extended_check(c),
                          unit_assumed(c, text))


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


def unconfirmed_reason(url: str) -> str:
    return f"couldn't confirm that {domain_of(url)} describes this exact product"


def fixable_problems(check: CandidateCheck) -> list[str]:
    """The problems research can fix: all but "the judge couldn't confirm this source"."""
    unconfirmed = unconfirmed_reason(check.candidate["source_url"]) if check.identifier == "unconfirmed" else None
    return [p for p in check.problems if p != unconfirmed]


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
        check.problems.append(unconfirmed_reason(check.candidate["source_url"]))


def actionable(checks: Sequence[CandidateCheck], can_research: bool) -> bool:
    """Did the rules or the judge reject something research can fix? A misquote, a value not in its
    quote, a wrong or missing model, or (while research can still look) a packed or extended size.
    A source the judge only couldn't confirm is not something research can fix."""
    soft = any(k.packed.kind == "packed" or k.extended.kind == "extended" for k in checks)
    return any(fixable_problems(k) for k in checks) or (can_research and soft)


@dataclass(frozen=True)
class Restored:
    candidates: list[Candidate]
    dims: Dims | None
    missing: list[str]
    kinds: list[str]  # "packed", "extended"


def restore_soft_rejections(candidates: Sequence[Candidate]) -> Restored | None:
    """Once research can't look again, bring back packed and extended sizes rejected only so it would look.

    They fill only axes nothing else gives, and go through the rules again
    (they get a warning). None when there was nothing to restore.
    """
    out = [dict(c) for c in candidates]
    taken = {c["axis"] for c in out if c.get("chosen")}
    kinds: list[str] = []
    for c in out:
        kind = next((k for r, k in SOFT_REASONS.items() if str(c.get("rejected", "")).startswith(r)), None)
        if kind and c["axis"] not in taken:
            del c["rejected"]
            c["chosen"] = True
            taken.add(c["axis"])
            kinds.append(kind)
    if not kinds:
        return None
    dims, missing = assemble_dims({c["axis"]: c["value_mm"] for c in out if c.get("chosen")})
    return Restored(out, dims, missing, list(dict.fromkeys(kinds)))  # type: ignore[arg-type]


def add_extended_notes(candidates: list[Candidate]) -> None:
    """Note the extended size on the chosen standard one: same source page, same axis ("extended: 1100 mm")."""
    for c in candidates:
        if not c.get("chosen") or c.get("rejected") or is_extended(c):
            continue
        for other in candidates:
            if (other is c or other["axis"] != c["axis"] or abs(other["value_mm"] - c["value_mm"]) < 0.5
                    or same_page_key(other["source_url"]) != same_page_key(c["source_url"]) or not is_extended(other)):
                continue
            note = f"extended: {round(other['value_mm'], 1):g} mm"
            if note not in str(c.get("note", "")):
                c["note"] = f"{c['note']}; {note}" if c.get("note") else note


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
    size_options: int = 0,
) -> Decision:
    """`size_options`: how many sizes the page lists for its variants without saying which is the
    selected one's; two or more is a verifier warning (−0.30)."""
    out = [dict(c) for c in candidates]
    rejected: list[tuple[str, str]] = []
    warnings: list[str] = []
    feedback: list[str] = []
    for check in checks:
        c = out[check.index]
        reason = check.problems[0] if check.problems else None
        if reason is None and check.packed.kind == "packed" and can_research:
            reason = f"{PACKED_REASON} (“{check.packed.word}”)"
        if reason is None and check.extended.kind == "extended" and can_research:
            reason = f"{EXTENDED_REASON} (“{check.extended.word}”); find the standard (folded) size"
        if reason is not None:
            c.update(chosen=False, rejected=reason)
            if check.problems and not fixable_problems(check):
                c["to_check"] = True  # only unconfirmed: the confirm form offers it to the user
            rejected.append((_what(c), reason))  # type: ignore[arg-type]
            feedback.append(f"Rejected {_what(c)}: {reason}.")  # type: ignore[arg-type]
        elif check.packed.warning:
            note = "may be the packed size" if check.packed.kind == "packed" else "may be the packed size (unclear)"
            c["warning"] = f"{note} (“{check.packed.word}”)"
            warnings.append(f"{_what(c)} {c['warning']}")  # type: ignore[arg-type]
        elif check.extended.warning:
            c["warning"] = f"may be the extended size (“{check.extended.word}”)"
            warnings.append(f"{_what(c)} {c['warning']}")  # type: ignore[arg-type]
        if reason is None and check.unit_assumed:
            note = f"the drawing prints no unit (read as {c.get('unit') or 'mm'})"
            c["warning"] = f"{c['warning']}; {note}" if c.get("warning") else note
            warnings.append(f"{_what(c)}: {note}")  # type: ignore[arg-type]

    if rejected:
        values = {c["axis"]: c["value_mm"] for c in out if c.get("chosen")}
        dims, missing = assemble_dims(values)
    add_extended_notes(out)  # type: ignore[arg-type]
    found_conflicts = conflicts(out)  # type: ignore[arg-type]
    warnings += [f"{conflict.describe()}" for conflict in found_conflicts]
    if size_options > 1:
        warnings.append(f"several sizes: the page lists {size_options} sizes for different variants; "
                        "check which one is yours on the confirm form")

    complete = bool(dims) and not missing
    result_score = None
    if complete:
        kept = [k for k in checks if not out[k.index].get("rejected")]
        chosen_url = site_url(kept[0].candidate) if kept else ""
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
