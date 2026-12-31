import runpy
from pathlib import Path

import pytest

history = runpy.run_path(str(Path("scripts") / "price-history.py"))
catalog = runpy.run_path(str(Path("scripts") / "refresh-catalog.py"))


def dataset(day, prices, nationwide=True):
    return {
        "updated_at": f"{day}T01:00:00+00:00",
        "nationwide": nationwide,
        "profile": "conus",
        "offer_count": len(prices),
        "offers": [
            {"upc": upc, "model": "Domane SL 5", "generation": 5,
             "color": "Black", "size": "ML", "price_usd": price}
            for upc, price in prices
        ],
    }


def test_history_minimum_and_same_day_replacement():
    append = history["append_snapshot"]
    h = {"schema_version": 1, "scans": {}, "variants": {}}
    append(h, dataset("2026-12-01", [("001", "1000"), ("001", "1200"), ("002", "900")]))
    append(h, dataset("2026-12-08", [("001", "950")]))
    assert h["variants"]["001"]["points"] == {"2026-12-01": 100000, "2026-12-08": 95000}
    assert h["variants"]["002"]["points"] == {"2026-12-01": 90000}
    append(h, dataset("2026-12-08", [("001", "975")]))
    assert h["variants"]["001"]["points"]["2026-12-08"] == 97500
    with pytest.raises(ValueError):
        append(h, dataset("2026-12-15", [("001", "500")], nationwide=False))
    assert "2026-12-15" not in h["scans"]


def test_catalog_scope():
    match = catalog["in_scope"]
    assert match("Domane SL 5 Gen 6", "Domane")
    assert match("Fuel EX 9.8 Gen 8", "Fuel EX")
    assert not match("Domane+ SL 5", "Domane")
    assert not match("Domane SL 5 Frameset", "Domane")
    assert not match("Fuel EXe 9.8", "Fuel EX")
    assert not match("Domane Kids 5", "Domane")


def test_refresh_is_append_only_and_checks_identity(monkeypatch):
    refresh = catalog["refresh"]
    globals_ = refresh.__globals__
    from types import SimpleNamespace

    p = {"key": "old", "family": "Domane", "style": "77555", "probe_upc": "101",
         "name": "Domane SL 5 Gen 5", "variants": [{"upc": "101", "size": "ML", "color": "Black"}]}
    retired = {"key": "retired", "family": "Domane", "style": "99999", "probe_upc": "201",
               "name": "Domane SL 5 Gen 4", "variants": [{"upc": "201", "size": "56", "color": "Red"}]}
    data = {"families": [{"family": "Domane", "category": "road"}], "products": [p, retired]}
    monkeypatch.setitem(globals_, "discover", lambda *_: [
        SimpleNamespace(code="77555", name="Domane SL 5 Gen 5"),
        SimpleNamespace(code="88000", name="Domane SL 5 Gen 6"),
    ])
    monkeypatch.setitem(globals_, "variant_rows", lambda _, card: (
        [{"upc": "101", "size": "ML", "color": "Black"},
         {"upc": "102", "size": "ML", "color": "Blue"}] if card.code == "77555" else
        [{"upc": "301", "size": "ML", "color": "Green"}]
    ))
    monkeypatch.setitem(globals_, "_locally_identity",
                        lambda _, __, upc: (1, "77555") if upc in {"101", "102"} else (2, "88000"))
    assert refresh(data, None, None) == (1, 2)
    assert [r["upc"] for r in p["variants"]] == ["101", "102"]
    assert retired in data["products"]
    assert data["products"][-1]["variants"][0]["upc"] == "301"
    assert refresh(data, None, None) == (0, 0)


def test_manifest_needs_complete_unique_products(tmp_path):
    import json

    load = catalog["load_catalog_manifest"]
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps({"total": 1, "products": [
        {"code": "77555", "name": "Domane SL 5 Gen 5"}]}))
    assert load(path)[0].code == "77555"
    path.write_text(json.dumps({"total": 2, "products": [
        {"code": "77555", "name": "Domane SL 5 Gen 5"}]}))
    with pytest.raises(ValueError):
        load(path)
