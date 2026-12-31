#!/usr/bin/env python3
"""Monthly, append-only discovery of US bikes in the ten existing families.

The public JavaScript-rendered all-bike listing is the catalog source;
product variant parsing is shared with the existing Trek CLI.
No listing is removed, and additions require exact UPC/size/color plus a
Locally identity consistent with all other variants of its product.
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import yaml

from bike_price_alerts.brands.trek.config import load_config
from bike_price_alerts.brands.trek.framework import (
    CatalogProduct,
    _PRODUCT_URL,
    _attribute_labels,
    _locally_identity,
    _variant_size_color,
)
from bike_price_alerts.brands.trek.product_scan import load_top_seller_watches
from bike_price_alerts.core.http import HTTPClient

MAX_PAGES = 12
CATALOG_URL = "https://www.trekbikes.com/us/en_US/bikes/c/B100/"
PAGE_SIZE = 72
EXCLUDE = re.compile(r"\b(?:framesets?|frame|kids?|junior|used|refurbished)\b", re.I)


def in_scope(name, family):
    return (
        "+" not in name
        and not EXCLUDE.search(name)
        and re.match(
            rf"^{re.escape(family)}\s+(?:(?:SLR|SL|ALR|AL)\s+)?\d", name, re.I
        ) is not None
    )


def rendered_catalog():
    """Read the normal publicly rendered all-bike list and verify all pages."""
    from playwright.sync_api import sync_playwright

    cards = {}
    url = f"{CATALOG_URL}?pageSize={PAGE_SIZE}"
    expected_total = None
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(locale="en-US")
            for page_number in range(MAX_PAGES):
                response = page.goto(url, wait_until="domcontentloaded", timeout=60000)
                if response is None or not response.ok:
                    raise ValueError(f"Trek catalog page did not load successfully (HTTP {response.status if response else 'unknown'})")
                result_heading = page.get_by_role("heading", name=re.compile(r"^[\d,]+ Results$"))
                result_heading.first.wait_for(timeout=60000)
                total = int(re.search(r"[\d,]+", result_heading.first.inner_text()).group().replace(",", ""))
                if expected_total is None:
                    expected_total = total
                if expected_total != total:
                    raise ValueError("Catalog result count changed during pagination")
                expected_count = min(PAGE_SIZE, total - len(cards))
                page.wait_for_function(
                    "expected => document.querySelectorAll('[id^=product-heading-]').length === expected",
                    arg=expected_count, timeout=60000,
                )
                rows = page.locator("[id^=product-heading-]").evaluate_all(
                    "els => els.map(el => ({code: el.id.replace('product-heading-', ''), name: el.innerText.trim()}))"
                )
                for row in rows:
                    if not row["code"].isdigit() or not row["name"] or row["code"] in cards:
                        raise ValueError("Missing or duplicate catalog product across pages")
                    cards[row["code"]] = CatalogProduct(row["code"], row["name"])
                print(f"Catalog page {page_number + 1}: {len(cards)}/{total} products", flush=True)
                if len(cards) == total:
                    return list(cards.values())
                next_page = page.get_by_role("link", name="Next page", exact=True)
                href = next_page.get_attribute("href")
                if not href or urlparse(href).netloc != "www.trekbikes.com" or urlparse(href).path != urlparse(CATALOG_URL).path:
                    raise ValueError("Missing or unexpected catalog next page")
                if href == url:
                    raise ValueError("Catalog pagination did not advance")
                url = href
            raise ValueError(f"Catalog paging exceeded {MAX_PAGES} pages")
        finally:
            browser.close()


def load_catalog_manifest(path: Path):
    """Accept a complete code/name listing exported from the official UI.

    The manifest is only discovery input: every addition is still checked
    against the product API and the exact Locally UPC identity.
    """
    data = json.loads(path.read_text())
    rows = data.get("products")
    if (not isinstance(rows, list) or not rows or data.get("total") != len(rows)):
        raise ValueError("Catalog manifest is not a complete product listing")
    cards = {}
    for row in rows:
        code, name = str(row.get("code") or ""), str(row.get("name") or "").strip()
        if not code.isdigit() or not name or code in cards:
            raise ValueError("Invalid or duplicate catalog product in manifest")
        cards[code] = CatalogProduct(code, name)
    return list(cards.values())


def discover(cards, family):
    products = [card for card in cards if in_scope(card.name, family)]
    if not products:
        raise ValueError(f"{family}: no in-scope complete bikes")
    print(f"{family}: {len(products)} products from rendered US catalog")
    return products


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


def refresh(catalog, http, config, cards=None):
    products = catalog["products"]
    by_upc = {str(v["upc"]): p for p in products for v in p["variants"]}
    added_products = added_variants = 0
    for family in catalog["families"]:
        for card in discover(cards, family["family"]):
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
                    "source": CATALOG_URL,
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
    parser.add_argument("--cards-file", type=Path, help="Complete official catalog code/name manifest")
    args = parser.parse_args()
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    if args.marker.exists() and not args.force:
        if json.loads(args.marker.read_text()).get("month") == month:
            print("Catalog already checked this month")
            return
    original = args.catalog.read_text()
    catalog = yaml.safe_load(original)
    cards = load_catalog_manifest(args.cards_file) if args.cards_file else rendered_catalog()
    with HTTPClient() as http:
        additions = refresh(catalog, http, load_config(Path("examples/trek.yaml")), cards)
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
