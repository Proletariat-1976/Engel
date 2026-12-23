"""Cover quote loader for Engel (backed by editable data/quotes.json)."""

from __future__ import annotations

import json
import random
from pathlib import Path

from app.core.models import QuoteCategoryFilter, QuoteItem
from app.paths import QUOTES_PATH


DEFAULT_FALLBACK_QUOTE = QuoteItem(
    id="q_fallback",
    category="revolutionary",
    sub_category="stalin",
    text="语言是手段、工具，人们利用它来彼此交际，交流思想，达到互相了解。",
    translation=None,
    author="斯大林",
    source="《马克思主义和语言学问题》（1950）",
)


def load_quotes(path: Path | None = None) -> list[QuoteItem]:
    """Read quotes from data/quotes.json gracefully."""
    target = path or QUOTES_PATH
    if not target.exists():
        return [DEFAULT_FALLBACK_QUOTE]
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            return [DEFAULT_FALLBACK_QUOTE]
        items: list[QuoteItem] = []
        for idx, row in enumerate(raw):
            if not isinstance(row, dict) or not row.get("text"):
                continue
            items.append(
                QuoteItem(
                    id=str(row.get("id") or f"q_{idx + 1}"),
                    category="sla" if row.get("category") == "sla" else "revolutionary",
                    sub_category=str(row.get("sub_category") or ""),
                    text=str(row["text"]),
                    translation=row.get("translation"),
                    author=str(row.get("author") or "佚名"),
                    source=str(row.get("source") or ""),
                )
            )
        return items or [DEFAULT_FALLBACK_QUOTE]
    except Exception:
        return [DEFAULT_FALLBACK_QUOTE]


def pick_random_quote(
    category: QuoteCategoryFilter = "all",
    exclude_id: str | None = None,
    path: Path | None = None,
    *, quotes: list[QuoteItem] | None = None,
) -> QuoteItem:
    """Pick a random quote matching the configured filter, avoiding immediate repeat."""
    quotes = quotes or load_quotes(path)
    if category != "all":
        filtered = [q for q in quotes if q.category == category]
        if filtered:
            quotes = filtered
    if exclude_id and len(quotes) > 1:
        candidates = [q for q in quotes if q.id != exclude_id]
        if candidates:
            quotes = candidates
    return random.choice(quotes)
