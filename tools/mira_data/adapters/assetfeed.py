"""AssetFeed daily mention counts -> canonical ``attention_signal`` (API key).

Crowd attention only: how many mentions AssetFeed counted for one asset per UTC
day. It is a ``sentiment`` / ``weak_signal`` source (L4) for monitoring, never an
anchor for a thesis. The adapter asks for 7 days and takes whatever days arrived;
the data is late, so the latest day is normally not today. It does not compare
days: stock mentions often drop on weekends.
"""

from __future__ import annotations

import datetime as _dt
import re
import urllib.parse
from typing import Optional

from .. import config, net
from ..canonical import POSTURES, CanonicalRecord, FetchResult

CHART_URL = "https://api.assetfeed.com/api/v2/get_chart_data"
KEY_NAME = "ASSETFEED_API_KEY"
DAYS = 7
ASSET_CLASSES = ("crypto", "stock", "etf", "forex", "commodity")
SERIES_COLUMNS = ["date", "mentions"]
_IDENTIFIER = re.compile(r"[A-Za-z0-9._-]+")
_HINTS = {
    401: f"check {KEY_NAME}",
    422: "no mention data for this asset",
    429: "request limit reached, try later",
}


def fetch_attention_signal(
    symbol: str,
    *,
    as_of: Optional[str] = None,
    market_scope: str = "US",
) -> FetchResult:
    """``symbol`` is a stock ticker (``AAPL``) or ``class:identifier``
    (``etf:SPY``, ``crypto:bitcoin``, ``forex:EUR-USD``)."""
    asset_class, identifier = _parse_symbol(symbol)
    key = config.get(KEY_NAME)
    if not key:
        raise net.FetchError(
            f"source_gap: {KEY_NAME} is not set (environment or private/mira-data.env)")

    as_of = as_of or _dt.date.today().isoformat()
    query = {"class": asset_class, "identifier": identifier, "kind": "mentions", "days": DAYS}
    url = f"{CHART_URL}?{urllib.parse.urlencode(query)}"
    try:
        # AssetFeed needs no contact address, so do not send the one in MIRA_HTTP_UA.
        payload = net.get_json(url, headers={"Authorization": f"Bearer {key}",
                                             "User-Agent": "Mira-market-research-agents"})
    except net.FetchError as exc:
        hint = _HINTS.get(exc.status)
        if not hint:
            raise
        raise net.FetchError(f"source_gap: {exc} ({hint})", status=exc.status, url=url) from exc

    rows = _rows(payload, as_of)
    if not rows:
        raise net.FetchError(
            f"source_gap: no AssetFeed mention counts for {asset_class}:{identifier} up to {as_of}")

    latest = rows[-1]
    day = _dt.date.fromisoformat(latest["date"])
    research_object = identifier.upper()
    rec = CanonicalRecord(
        family="attention_signal", research_object=research_object, market_scope=market_scope,
        metric="mention_count_daily", value=latest["mentions"], unit="mentions_per_day",
        period=latest["date"], period_type="calendar_period", as_of_date=as_of,
        source_date=latest["date"], posture=POSTURES["assetfeed"], url_or_path=url,
        confidence="low",
        claim_text=(
            f"AssetFeed counted {latest['mentions']} mentions of {research_object} on "
            f"{latest['date']} ({day.strftime('%A')}, UTC). Attention only, "
            "not a basis for a thesis."),
        provenance={"tag": "get_chart_data kind=mentions", "asset_class": asset_class,
                    "identifier": identifier, "days": DAYS},
    )
    series = {
        "name": f"attention_signal-{asset_class}-{research_object}",
        "columns": SERIES_COLUMNS,
        "units": {"mentions": "mentions_per_day"},
        "rows": rows,
    }
    return FetchResult([rec], series=series)


def _parse_symbol(symbol: str) -> tuple[str, str]:
    asset_class, sep, identifier = symbol.strip().partition(":")
    if not sep:
        asset_class, identifier = "stock", asset_class
    asset_class = asset_class.lower()
    if asset_class not in ASSET_CLASSES or not _IDENTIFIER.fullmatch(identifier):
        raise net.FetchError(
            f"source_gap: expected TICKER or class:identifier with class in "
            f"{'/'.join(ASSET_CLASSES)}, got {symbol!r}")
    if asset_class in ("crypto", "commodity"):
        return asset_class, identifier.lower()
    return asset_class, identifier.upper()


def _rows(payload, as_of: str) -> list[dict]:
    """Days that have a count, oldest first. A null day is missing, not zero."""
    if not isinstance(payload, dict) or not payload.get("success"):
        raise net.FetchError("source_gap: AssetFeed did not return a successful response")
    data = payload.get("data")
    series = data.get("series") if isinstance(data, dict) else None
    rows = []
    for point in series or []:
        value = point.get("value")
        date = point.get("date")
        if isinstance(value, (int, float)) and date and date <= as_of:
            rows.append({"date": date, "mentions": value})
    return sorted(rows, key=lambda row: row["date"])
