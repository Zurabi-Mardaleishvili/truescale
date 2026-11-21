"""Turn extracted dimension values into candidates and a Fit Box (pure functions)."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from app.graph.state import Candidate, Dims
from app.tools.jsonld import Dimension, ProductData

# Horizontal axes in the order they fill the box's length (X) then width (Z).
# Stores write "width x depth x height", so width becomes length_mm and depth width_mm.
HORIZONTAL_AXES = ("width", "length", "depth")


def to_candidate(d: Dimension, source_url: str, chosen: bool = False) -> Candidate:
    candidate: Candidate = {
        "axis": d.axis,
        "value_mm": d.value_mm,
        "method": d.syntax,
        "field": d.field,
        "evidence": d.raw,
        "source_url": source_url,
        "chosen": chosen,
    }
    if d.packed:
        candidate["packed"] = True
    if d.min_mm is not None:
        candidate["min_mm"] = d.min_mm
    if d.note:
        candidate["note"] = d.note
    return candidate


def candidates_from(product: ProductData, source_url: str) -> list[Candidate]:
    return [to_candidate(d, source_url) for d in product.dimensions]


def first_values(dimensions: Iterable[Dimension]) -> tuple[dict[str, float], list[str]]:
    """The first value per axis, and the axes that also had a different value."""
    values: dict[str, float] = {}
    conflicts: list[str] = []
    for d in dimensions:
        if d.axis not in values:
            values[d.axis] = d.value_mm
        elif values[d.axis] != d.value_mm and d.axis not in conflicts:
            conflicts.append(d.axis)
    return values, conflicts


BOX_FIELDS = ("length_mm", "width_mm", "height_mm")
CYLINDER_FIELDS = ("diameter_mm", "height_mm")


def assemble_dims(values: Mapping[str, float]) -> tuple[Dims | None, list[str]]:
    """What the page gave towards a Fit Box, and the fields still missing.

    A diameter makes a cylinder; any horizontal side makes a box (sides fill
    length, then width). With only a height, the shape is unknown and
    "shape" is missing. With nothing at all: (None, ["shape"]).
    The dims are complete when the missing list is empty.
    """
    height = values.get("height")
    if (diameter := values.get("diameter")) is not None:
        dims: Dims = {"shape": "cylinder", "diameter_mm": diameter}
        fields = CYLINDER_FIELDS
    elif horizontal := [values[axis] for axis in HORIZONTAL_AXES if axis in values][:2]:
        dims = {"shape": "box", **dict(zip(("length_mm", "width_mm"), horizontal))}  # type: ignore[typeddict-item]
        fields = BOX_FIELDS
    elif height is not None:
        return {"height_mm": height}, ["shape"]
    else:
        return None, ["shape"]
    if height is not None:
        dims["height_mm"] = height
    return dims, [f for f in fields if f not in dims]


def used_axes(values: Mapping[str, float]) -> set[str]:
    """The axes assemble_dims takes from these values."""
    if "diameter" in values:
        used = {"diameter"}
    else:
        used = set([axis for axis in HORIZONTAL_AXES if axis in values][:2])
    return used | ({"height"} if "height" in values else set())


def describe_partial(dims: Mapping[str, object] | None, missing: list[str]) -> str:
    """'Found diameter 200 mm (cylinder); missing height' for incomplete dims."""
    if not dims:
        return "No dimensions found"
    found = ", ".join(f"{k.removesuffix('_mm')} {_mm(v)} mm" for k, v in dims.items() if k != "shape")  # type: ignore[arg-type]
    shape = f" ({dims['shape']})" if dims.get("shape") else ""
    return f"Found {found}{shape}; missing {', '.join(m.removesuffix('_mm') for m in missing)}"


def _mm(value: float) -> str:
    return f"{round(value, 1):g}"


def describe_dims(dims: Mapping[str, object]) -> str:
    """'600 × 425 × 1700 mm (box)' or '⌀200 × 300 mm (cylinder)'."""
    if dims.get("shape") == "cylinder":
        return f"⌀{_mm(dims['diameter_mm'])} × {_mm(dims['height_mm'])} mm (cylinder)"  # type: ignore[arg-type]
    sides = (dims["length_mm"], dims["width_mm"], dims["height_mm"])
    return " × ".join(_mm(v) for v in sides) + " mm (box)"  # type: ignore[arg-type]


def same_dims(a: Mapping[str, object] | None, b: Mapping[str, object] | None, tolerance_mm: float = 0.5) -> bool:
    """True when both describe the same shape with every side within the tolerance."""
    if not a or not b or a.get("shape") != b.get("shape") or a.keys() != b.keys():
        return False
    return all(
        abs(float(a[k]) - float(b[k])) <= tolerance_mm  # type: ignore[arg-type]
        for k in a if k != "shape"
    )


# --- comparing with a hand-verified size (eval/fixtures/expected.yaml) ----------------------------


@dataclass(frozen=True)
class DimError:
    """One side of a found Fit Box against the verified size."""

    name: str  # height, diameter, longer side, shorter side
    expected_mm: float
    found_mm: float | None  # None: not found

    @property
    def error_mm(self) -> float | None:
        return None if self.found_mm is None else round(self.found_mm - self.expected_mm, 1)

    @property
    def error_pct(self) -> float | None:
        if self.error_mm is None or not self.expected_mm:
            return None
        return round(100 * self.error_mm / self.expected_mm, 1)


def _horizontal(dims: Mapping[str, object]) -> list[float]:
    """A Fit Box's two horizontal sides, longer first (a cylinder's are its diameter)."""
    if dims.get("shape") == "cylinder" and "diameter_mm" in dims:
        return [float(dims["diameter_mm"])] * 2  # type: ignore[arg-type]
    return sorted((float(dims[k]) for k in ("length_mm", "width_mm") if k in dims), reverse=True)  # type: ignore[arg-type]


def compare_dims(found: Mapping[str, object] | None, shape: str, expected: Mapping[str, float]) -> list[DimError]:
    """Each verified side against the found Fit Box, independent of which side the page calls width.

    `expected` uses the page's axis names (width, depth, length, height, diameter).
    Horizontal sides are matched longer to longer, shorter to shorter.
    """
    found = found or {}
    rows: list[DimError] = []
    if shape == "cylinder":
        if "diameter" in expected:
            got = found.get("diameter_mm") if found.get("shape") == "cylinder" else (_horizontal(found) or [None])[0]
            rows.append(DimError("diameter", expected["diameter"], None if got is None else float(got)))  # type: ignore[arg-type]
    else:
        sides = sorted((v for k, v in expected.items() if k in HORIZONTAL_AXES), reverse=True)
        got_sides = _horizontal(found)
        for i, (name, value) in enumerate(zip(("longer side", "shorter side"), sides)):
            rows.append(DimError(name, value, got_sides[i] if i < len(got_sides) else None))
    if "height" in expected:
        height = found.get("height_mm")
        rows.append(DimError("height", expected["height"], None if height is None else float(height)))  # type: ignore[arg-type]
    return rows
