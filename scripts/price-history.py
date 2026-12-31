#!/usr/bin/env python3
"""Append verified US weekly price snapshots, one minimum per UPC and scan date."""
import argparse
import json
import subprocess
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path


def price_cents(value):
    try:
        price = Decimal(str(value))
        if price.is_finite() and price > 0:
            return int((price * 100).quantize(Decimal("1")))
    except (InvalidOperation, ValueError, OverflowError):
        pass
    raise ValueError(f"Invalid price: {value!r}")


def append_snapshot(history, dataset):
    if dataset.get("nationwide") is not True or dataset.get("profile") != "conus":
        raise ValueError("Only successful nationwide datasets can enter history")
    offers = dataset.get("offers")
    if not isinstance(offers, list) or not offers or dataset.get("offer_count") != len(offers):
        raise ValueError("Missing or inconsistent offers")
    timestamp = datetime.fromisoformat(dataset["updated_at"])
    if timestamp.tzinfo is None:
        raise ValueError("Scan timestamp must include timezone")
    day = timestamp.astimezone(timezone.utc).date().isoformat()
    if history.get("schema_version") != 1:
        raise ValueError("Unknown history schema")
    scans = history["scans"]
    if day in scans and datetime.fromisoformat(scans[day]) > timestamp:
        return history  # Never replace newer data with an older same-day scan.
    variants = history["variants"]
    minima = {}
    for offer in offers:
        upc = str(offer.get("upc") or "")
        if not upc:
            continue
        price = price_cents(offer["price_usd"])
        dimensions = {key: offer.get(key) for key in ("model", "generation", "size", "color")}
        if upc in minima and minima[upc][0] != dimensions:
            raise ValueError(f"Inconsistent UPC metadata: {upc}")
        if upc not in minima or price < minima[upc][1]:
            minima[upc] = (dimensions, price)
    if not minima:
        raise ValueError("No UPC-specific observations")
    # Same day replacement is an entire snapshot, not an artificial minimum across runs.
    for row in variants.values():
        row["points"].pop(day, None)
    for upc, (dimensions, price) in minima.items():
        row = variants.setdefault(upc, {**dimensions, "points": {}})
        row.update(dimensions)
        row["points"][day] = price
    history["variants"] = {upc: row for upc, row in variants.items() if row["points"]}
    scans[day] = timestamp.isoformat()
    return history


def backfill_history(history, prices_path):
    """Import committed verified snapshots in chronological order (no network scan)."""
    path = prices_path.as_posix()
    commits = subprocess.check_output(
        ["git", "log", "--reverse", "--format=%H", "--", path], text=True,
    ).splitlines()
    for commit in commits:
        snapshot = json.loads(subprocess.check_output(["git", "show", f"{commit}:{path}"]))
        if snapshot.get("nationwide") is not True or snapshot.get("profile") != "conus":
            print(f"Skipping non-nationwide historic snapshot {commit[:8]}")
            continue
        append_snapshot(history, snapshot)
    print(f"Backfilled {len(history['scans'])} verified historical scan dates")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prices", type=Path)
    parser.add_argument("history", type=Path)
    parser.add_argument("--backfill", action="store_true", help="Read committed price snapshots")
    args = parser.parse_args()
    dataset = json.loads(args.prices.read_text())
    history = (json.loads(args.history.read_text()) if args.history.exists() else
               {"schema_version": 1, "scans": {}, "variants": {}})
    if args.backfill and not args.history.exists():
        backfill_history(history, args.prices)
    result = append_snapshot(history, dataset)
    tmp = args.history.with_suffix(".tmp")
    tmp.write_text(json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n")
    tmp.replace(args.history)
    print(f"History: {len(result['scans'])} scan dates; {len(result['variants'])} UPCs")


if __name__ == "__main__":
    main()
