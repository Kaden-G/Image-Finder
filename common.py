"""
Shared utilities for Asset Image Finder (CLI + Web UI).
"""

import csv
import io
import re
import sys
from collections import defaultdict
from pathlib import Path

REQUIRED_COLUMNS = {'short description', 'manufacturer'}


def clean_manufacturer(value: str) -> str:
    """Strip internal codes like 'CISCO SYSTEMS INC. - 0GX96' -> 'CISCO SYSTEMS INC.'"""
    value = value.strip()
    value = re.sub(r'\s*-\s*[A-Z0-9]{4,}$', '', value).strip()
    return value


def _normalize_fieldnames(raw_fieldnames: list[str]) -> list[str]:
    return [f.strip().lstrip('\ufeff').lower() for f in raw_fieldnames]


def _clean_row(row: dict) -> dict:
    return {k.strip().lstrip('\ufeff').lower(): v.strip() for k, v in row.items()}


def load_csv_from_path(input_path: Path) -> tuple[list[dict], list[str]]:
    """Read CSV from disk. Returns (rows, fieldnames). Exits on error."""
    with open(input_path, newline='', encoding='utf-8-sig') as f:
        reader = csv.DictReader(f)
        raw_fieldnames = reader.fieldnames or []
        fieldnames = _normalize_fieldnames(raw_fieldnames)

        missing = [c for c in REQUIRED_COLUMNS if c not in fieldnames]
        if missing:
            print(f"Error: CSV missing required columns: {missing}")
            print(f"Found columns: {fieldnames}")
            sys.exit(1)

        rows = [_clean_row(row) for row in reader]

    if not rows:
        print("Error: CSV is empty")
        sys.exit(1)

    return rows, fieldnames


def load_csv_from_bytes(data: bytes) -> tuple[list[dict], list[str]]:
    """Read CSV from raw bytes. Returns (rows, fieldnames). Raises ValueError on error."""
    text = data.decode('utf-8-sig')
    reader = csv.DictReader(io.StringIO(text))
    raw_fieldnames = reader.fieldnames or []
    fieldnames = _normalize_fieldnames(raw_fieldnames)

    missing = [c for c in REQUIRED_COLUMNS if c not in fieldnames]
    if missing:
        raise ValueError(f"CSV missing required columns: {missing}. Found: {fieldnames}")

    rows = [_clean_row(row) for row in reader]
    return rows, fieldnames


def deduplicate(rows: list[dict]) -> tuple[list[tuple], dict]:
    """
    Group rows by (manufacturer, description).
    Returns (unique_assets, key_to_indices) where unique_assets is
    [(cache_key, manufacturer, description), ...].
    """
    key_to_indices = defaultdict(list)
    key_to_asset = {}
    for i, row in enumerate(rows):
        mfr = clean_manufacturer(row.get('manufacturer', ''))
        desc = row.get('short description', '').strip()
        key = f"{mfr.lower()}|||{desc.lower()}"
        key_to_indices[key].append(i)
        if key not in key_to_asset:
            key_to_asset[key] = (mfr, desc)
    unique = [(k, key_to_asset[k][0], key_to_asset[k][1]) for k in key_to_asset]
    return unique, dict(key_to_indices)
