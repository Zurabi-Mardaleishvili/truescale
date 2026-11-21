"""Check scripts/norms_draft.yaml and, after review, upsert it into category_norms (plan section 4).

Usage (PowerShell, from agent-service/):
    uv run python ../scripts/seed_norms.py                          # check the draft, print a summary
    uv run --env-file .env python ../scripts/seed_norms.py --insert # upsert into category_norms

Without --insert nothing touches the database. With it, every entry is
inserted or updated by id in one transaction (needs DATABASE_URL); rows in
the table that the file no longer has are listed, not deleted
(confirmations.category_id points at them). Restart the backend afterwards:
it reads the catalog once at startup.
"""

import argparse
import os
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent-service"))

from app.rag.norms import NormError, NormsCatalog, norm_row, parse_norm  # noqa: E402
from app.verify.rules import CategoryNorm  # noqa: E402

DRAFT = ROOT / "scripts" / "norms_draft.yaml"

UPSERT = """
insert into category_norms (id, name, description, shape, min_mm, max_mm, aspect_rules)
values (%(id)s, %(name)s, %(description)s, %(shape)s, %(min_mm)s, %(max_mm)s, %(aspect_rules)s)
on conflict (id) do update set
    name = excluded.name, description = excluded.description, shape = excluded.shape,
    min_mm = excluded.min_mm, max_mm = excluded.max_mm, aspect_rules = excluded.aspect_rules
"""


def load_draft(path: Path) -> NormsCatalog:
    entries = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(entries, list):
        raise SystemExit(f"{path.name}: expected a list of categories")
    norms, errors = [], []
    for index, entry in enumerate(entries, start=1):
        try:
            norms.append(parse_norm(entry if isinstance(entry, dict) else {}))
        except NormError as exc:
            errors.append(f"  entry {index}: {exc}")
    if errors:
        raise SystemExit(f"{path.name} has problems:\n" + "\n".join(errors))
    try:
        return NormsCatalog(norms)
    except NormError as exc:
        raise SystemExit(f"{path.name}: {exc}") from None


def ranges(norm: CategoryNorm) -> str:
    return ", ".join(f"{side} {norm.min_mm[side]:g}-{norm.max_mm[side]:g}" for side in norm.min_mm)


def insert(catalog: NormsCatalog) -> None:
    import psycopg
    from psycopg.types.json import Jsonb

    url = os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit("DATABASE_URL is not set: run with --env-file .env from agent-service/")
    with psycopg.connect(url) as conn:  # one transaction, committed when the block ends
        for category_id in catalog.ids:
            norm = catalog.get(category_id)
            assert norm is not None
            row = norm_row(norm)
            conn.execute(UPSERT, {**row, **{k: Jsonb(row[k]) for k in ("min_mm", "max_mm", "aspect_rules")}})
        in_table = {r[0] for r in conn.execute("select id from category_norms").fetchall()}
    print(f"Upserted {len(catalog)} categories into category_norms.")
    if extra := sorted(in_table - set(catalog.ids)):
        print(f"In the table but not in the file (left as they are): {', '.join(extra)}")
    print("Restart the backend to load them.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--insert", action="store_true", help="upsert the checked draft into category_norms")
    args = parser.parse_args()
    catalog = load_draft(DRAFT)
    for category_id in catalog.ids:
        norm = catalog.get(category_id)
        assert norm is not None
        print(f"{norm.id:<24} {norm.shape:<8} {ranges(norm)}")
    print(f"\n{len(catalog)} categories, all valid.")
    if args.insert:
        insert(catalog)
    else:
        print("Nothing written. After review: uv run --env-file .env python ../scripts/seed_norms.py --insert")


if __name__ == "__main__":
    main()
