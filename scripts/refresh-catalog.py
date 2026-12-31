#!/usr/bin/env python3
"""Monthly, append-only discovery of US bikes in the ten existing families.

Catalog card and product parsing are shared with the existing Trek CLI.
No listing is removed, and additions require exact UPC/size/color plus a
Locally identity consistent with all other variants of its product.
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote

import yaml

from bike_price_alerts.brands.trek.config import load_config
from bike_price_alerts.brands.trek.framework import (
    CatalogProduct,
    _PRODUCT_URL,
    _SEARCH_URL,
    _attribute_labels,
    _catalog_cards,
    _locally_identity,
    _variant_size_color,
)
from bike_price_alerts.brands.trek.product_scan import load_top_seller_watches
from bike_price_alerts.core.http import HTTPClient

MAX_PAGES = 12
CATALOG_SEARCH_API = "https://api.trekbikes.com/occ/v2/us/products/search"
EXCLUDE = re.compile(r"\b(?:framesets?|frame|kids?|junior|used|refurbished)\b", re.I)


def in_scope(name, family):
    return (
        "+" not in name
        and not EXCLUDE.search(name)
        and re.match(
            rf"^{re.escape(family)}\s+(?:(?:SLR|SL|ALR|AL)\s+)?\d", name, re.I
        ) is not None
    )


def discover_api(http, family):
    """Read the public commerce catalog's structured search results if available."""
    products = {}
    for page in range(MAX_PAGES):
        response = http.get(
            CATALOG_SEARCH_API,
            params={"query": family, "currentPage": page, "pageSize": 100, "fields": "FULL"},
            headers={"Accept": "application/json"},
        )
        payload = response.json()
        data = payload.get("data", payload)
        if not isinstance(data, dict) or not isinstance(data.get("products"), list):
            return []
        rows = data["products"]
        for row in rows:
            code, name = str(row.get("code") or ""), str(row.get("name") or "")
            if code.isdigit() and in_scope(name, family):
                products[code] = CatalogProduct(code, name)
        pagination = data.get("pagination") or {}
        total_pages = pagination.get("totalPages")
        if total_pages is not None:
            if page + 1 >= int(total_pages):
                return list(products.values())
        elif len(rows) < 100:
            return list(products.values())
    raise ValueError(f"{family}: structured search paging exceeded {MAX_PAGES} pages")


def discover(http, family):
    try:
        results = discover_api(http, family)
    except HTTPError as exc:
        if exc.code not in (400, 404, 405):
            raise
        results = []
    except json.JSONDecodeError:
        results = []
    if results:
        print(f"{family}: {len(results)} products from structured catalog")
        return results

    # The original CLI uses the public HTML search. Keep the initial URL
    # unchanged, and only use the paging parameter after page one.
    products = {}
    seen_pages = set()
    for page in range(MAX_PAGES):
        url = _SEARCH_URL.format(query=quote(family))
        if page:
            url += f"&page={page}"
        cards = _catalog_cards(http.get(url, headers={"Accept": "text/html"}).text)
        if not cards:
            if page == 0:
                raise ValueError(f"{family}: no catalog cards from structured or HTML search")
            break
        signature = tuple(sorted(card.code for card in cards))
        if signature in seen_pages:
            break
        seen_pages.add(signature)
        for card in cards:
            if in_scope(card.name, family):
                products[card.code] = card
    else:
        raise ValueError(f"{family}: catalog paging exceeded {MAX_PAGES} pages")
    if not products:
        raise ValueError(f"{family}: no in-scope complete bikes")
    print(f"{family}: {len(products)} products from HTML catalog")
    return list(products.values())


def variant_rows(http, card):
    payload = http.get(_PRODUCT_URL.format(code=card.code), headers={"Accept": "application/json"}).json()
    body = payload.get("data", payload)
    if not isinstance(body, dict):
        raise ValueError(f"{card.name}: unexpected product payload")
    labels = _attribute_labels(body)
    rows = {}
    for raw in body.get("variants") or []:
        upc = str(raw.get("upc") or "").strip()
        size, color = _variant_size_color(raw, labels)
        if not upc or not size or not color:
            raise ValueError(f"{card.name}: variant missing UPC, size or color")
        if not upc.isdigit() or len(upc) not in (12, 13, 14):
            raise ValueError(f"{card.name}: invalid UPC {upc}")
        row = {"upc": upc, "size": size, "color": color}
        if upc in rows and rows[upc] != row:
            raise ValueError(f"{card.name}: conflicting catalog variant {upc}")
        rows[upc] = row
    if not rows:
        raise ValueError(f"{card.name}: no complete variants")
    return list(rows.values())


def refresh(catalog, http, config):
    products = catalog["products"]
    by_upc = {str(v["upc"]): p for p in products for v in p["variants"]}
    added_products = added_variants = 0
    for family in catalog["families"]:
        for card in discover(http, family["family"]):
            rows = variant_rows(http, card)
            existing = {p["key"]: p for r in rows if (p := by_upc.get(r["upc"])) is not None}
            if len(existing) > 1:
                raise ValueError(f"{card.name}: spans multiple configured products")
            target = next(iter(existing.values()), None)
            if target is not None and target["family"] != family["family"]:
                raise ValueError(f"{card.name}: UPC belongs to different family")
            fresh = [row for row in rows if row["upc"] not in by_upc]
            if not fresh:
                continue
            verified = {_locally_identity(http, config, row["upc"]) for row in fresh}
            if len(verified) != 1:
                raise ValueError(f"{card.name}: new variants have conflicting Locally identities")
            product_id, style = verified.pop()
            if target is not None:
                old_id, old_style = _locally_identity(http, config, target["probe_upc"])
                if (product_id, style) != (old_id, old_style) or style != str(target["style"]):
                    raise ValueError(f"{card.name}: new variants do not match existing product")
            else:
                if any(str(p["style"]) == style for p in products):
                    raise ValueError(f"{card.name}: style collision with existing product")
                slug = re.sub(r"[^a-z0-9]+", "_", card.name.casefold()).strip("_")
                target = {
                    "key": f"{slug}_{style}",
                    "family": family["family"],
                    "category": family["category"],
                    "name": card.name,
                    "style": style,
                    "source": _SEARCH_URL.format(query=quote(family["family"])),
                    "evidence": "Trek US catalog product " + card.code + "; Locally UPC identity verified",
                    "probe_upc": fresh[0]["upc"],
                    "variants": [],
                }
                if any(p["key"] == target["key"] for p in products):
                    raise ValueError(f"{card.name}: duplicate product key")
                products.append(target)
                added_products += 1
            for row in fresh:
                target["variants"].append({**row, "product_id": product_id})
                by_upc[row["upc"]] = target
                added_variants += 1
            print(f"{card.name}: added {len(fresh)} UPCs")
    return added_products, added_variants


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=Path("config/trek/top-sellers.yaml"))
    parser.add_argument("--marker", type=Path, default=Path("config/trek/catalog-refresh.json"))
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    if args.marker.exists() and not args.force:
        if json.loads(args.marker.read_text()).get("month") == month:
            print("Catalog already checked this month")
            return
    original = args.catalog.read_text()
    catalog = yaml.safe_load(original)
    with HTTPClient() as http:
        additions = refresh(catalog, http, load_config(Path("examples/trek.yaml")))
    # Preserve the original unless the catalog actually changed. Validate before replacing it.
    if any(additions):
        header = "\n".join(line for line in original.splitlines() if line.startswith("#")) + "\n"
        temp = args.catalog.with_suffix(".tmp")
        temp.write_text(header + yaml.safe_dump(catalog, sort_keys=False, allow_unicode=True))
        load_top_seller_watches(temp)
        temp.replace(args.catalog)
    marker = args.marker.with_suffix(".tmp")
    marker.write_text(json.dumps({"month": month, "added_products": additions[0],
                                  "added_variants": additions[1]}, indent=2) + "\n")
    marker.replace(args.marker)
    print(f"Added {additions[0]} products and {additions[1]} UPCs")


if __name__ == "__main__":
    main()
