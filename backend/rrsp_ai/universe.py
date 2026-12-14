from __future__ import annotations

import csv
from pathlib import Path
from .models import Instrument

UNIVERSE_PATH = Path(__file__).resolve().parents[1] / "data" / "universe.csv"

def _bool(value: str) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes"}

def load_universe(path: Path | None = None) -> list[Instrument]:
    source = path or UNIVERSE_PATH
    with source.open(newline="", encoding="utf-8-sig") as f:
        rows = csv.DictReader(f)
        result = []
        for row in rows:
            broker = row.get("broker_approved", "").strip().lower()
            result.append(Instrument(
                symbol=row["symbol"].strip().upper(), name=row["name"].strip(), exchange=row["exchange"].strip().upper(),
                currency=row["currency"].strip().upper(), security_type=row["security_type"].strip(),
                broker_approved=True if broker in {"true", "yes", "1"} else False if broker in {"false", "no", "0"} else None,
                is_leveraged=_bool(row.get("is_leveraged", "false")), is_otc=_bool(row.get("is_otc", "false")),
                listing_tier=int(row["listing_tier"]) if row.get("listing_tier", "").strip() else None,
                full_listing=_bool(row.get("full_listing", "true")), qualified_verified=_bool(row.get("qualified_verified", "false")),
            ))
        return result
