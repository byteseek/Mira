#!/usr/bin/env python3
"""Regression tests for the AssetFeed attention adapter (no network, no real key)."""

from __future__ import annotations

import contextlib
import csv
import datetime as dt
import io
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.mira_data import __main__ as cli
from tools.mira_data import net
from tools.mira_data.adapters import assetfeed
from tools.mira_data.validate import validate_bundle


KEY_ENV = {"ASSETFEED_API_KEY": "test-key"}
# Seven days ending the day before yesterday, as a late feed returns them.
DAYS = [(dt.date.today() - dt.timedelta(days=n)).isoformat() for n in range(8, 1, -1)]
COUNTS = [120, 130, 125, 40, 35, 118, 122]


def _payload(values=COUNTS) -> dict:
    return {
        "success": True,
        "data": {
            "asset": {"class": "stock", "identifier": "AAPL", "name": "Apple"},
            "kind": "mentions",
            "unit": "mentions per day",
            "days": 7,
            "series": [{"date": d, "value": v} for d, v in zip(DAYS, values)],
        },
        "meta": None,
    }


def _fetch(symbol="AAPL", payload=None, **kwargs):
    calls = []

    def fake_get_json(url, **options):
        calls.append((url, options))
        return payload or _payload()

    with mock.patch.dict(os.environ, KEY_ENV), mock.patch.object(net, "get_json", fake_get_json):
        return assetfeed.fetch_attention_signal(symbol, **kwargs), calls


def _assert_source_gap(call, needle: str) -> None:
    try:
        call()
    except net.FetchError as exc:
        assert needle in str(exc), str(exc)
    else:
        raise AssertionError("expected a source_gap")


def test_latest_arrived_day_becomes_a_weak_attention_claim() -> None:
    res, calls = _fetch()
    url, options = calls[0]
    assert url == ("https://api.assetfeed.com/api/v2/get_chart_data"
                   "?class=stock&identifier=AAPL&kind=mentions&days=7")
    assert options["headers"]["Authorization"] == "Bearer test-key"
    rec = res.records[0]
    assert (rec.value, rec.source_date) == (122, DAYS[-1])
    assert (rec.posture.claim_type, rec.posture.evidence_category) == ("sentiment", "weak_signal")
    assert "Attention only" in rec.claim_text
    assert [row["mentions"] for row in res.series["rows"]] == COUNTS
    print("ok seven days that end two days ago become one weak attention claim")


def test_class_prefix_selects_the_asset() -> None:
    _, calls = _fetch("crypto:Bitcoin")
    assert "class=crypto&identifier=bitcoin&" in calls[0][0]
    _assert_source_gap(lambda: _fetch("bond:US10Y"), "class:identifier")
    _assert_source_gap(lambda: _fetch("../AAPL"), "class:identifier")
    print("ok class:identifier is parsed and bad symbols are rejected")


def test_null_days_are_missing_not_zero() -> None:
    res, _ = _fetch(payload=_payload([120, 130, None, 40, 35, 118, None]))
    assert (res.records[0].value, res.records[0].source_date) == (118, DAYS[-2])
    assert [row["mentions"] for row in res.series["rows"]] == [120, 130, 40, 35, 118]
    _assert_source_gap(lambda: _fetch(payload=_payload([None] * 7)), "no AssetFeed mention counts")
    print("ok null days are skipped")


def test_as_of_excludes_later_days() -> None:
    res, _ = _fetch(as_of=DAYS[3])
    assert res.records[0].source_date == DAYS[3]
    assert len(res.series["rows"]) == 4
    print("ok --as-of hides days after the boundary")


def test_missing_key_and_api_errors_are_source_gaps() -> None:
    def no_network(*_args, **_kwargs):
        raise AssertionError("must not call the API without a key")

    with mock.patch.object(assetfeed.config, "get", lambda *_: None), \
            mock.patch.object(net, "get_json", no_network):
        _assert_source_gap(lambda: assetfeed.fetch_attention_signal("AAPL"), "ASSETFEED_API_KEY")

    def rejected(url, **_kwargs):
        raise net.FetchError(f"HTTP 422 for {url}", status=422, url=url)

    with mock.patch.dict(os.environ, KEY_ENV), mock.patch.object(net, "get_json", rejected):
        _assert_source_gap(lambda: assetfeed.fetch_attention_signal("AAPL"),
                           "no mention data for this asset")
    _assert_source_gap(lambda: _fetch(payload={"success": False}), "successful response")
    print("ok missing key and API errors are reported as source gaps")


def test_cli_emits_a_valid_private_bundle() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "bundle")
        with mock.patch.dict(os.environ, KEY_ENV), \
                mock.patch.object(net, "get_json", lambda *_a, **_k: _payload()), \
                contextlib.redirect_stdout(io.StringIO()):
            assert cli.main(["fetch", "attention_signal", "stock:AAPL", "--out", out]) == 0
        issues = validate_bundle(out)
        assert not issues, issues
        with open(os.path.join(out, "evidence-log.csv"), encoding="utf-8") as fh:
            row = next(csv.DictReader(fh))
        assert row["verification_status"] == "unverified"
        assert row["readiness_impact"] == "monitoring_only"
        with open(os.path.join(out, "dataset-manifest.json"), encoding="utf-8") as fh:
            manifest = json.load(fh)
        assert manifest["ingestion_route"] == "authorized_provider"
        assert manifest["storage_scope"] == "private"
        assert manifest["research_object"] == "AAPL"
        assert manifest["query"]["parameters"] == "class=stock&identifier=AAPL&kind=mentions&days=7"
        mentions = manifest["field_coverage"][1]
        assert (mentions["unit"], mentions["currency"]) == ("mentions_per_day", "not_applicable")
        assert "test-key" not in json.dumps(manifest)
    print("ok CLI bundle passes the validator and stays monitoring-only")


def main() -> None:
    test_latest_arrived_day_becomes_a_weak_attention_claim()
    test_class_prefix_selects_the_asset()
    test_null_days_are_missing_not_zero()
    test_as_of_excludes_later_days()
    test_missing_key_and_api_errors_are_source_gaps()
    test_cli_emits_a_valid_private_bundle()
    print("mira_data_assetfeed_tests: pass")


if __name__ == "__main__":
    main()
