#!/usr/bin/env python3
"""
Asset Image Finder
Reads a CSV with 'Short description' and 'Manufacturer' columns,
finds and downloads SAP-ready product images for each asset.

Features:
- Pre-deduplication: searches once per unique (manufacturer, description) pair
- Auto-batching: stops when daily/monthly quota is reached, resumes next run
- Multi-key support: rotates through SERPAPI_KEY, SERPAPI_KEY_2, SERPAPI_KEY_3, ...
"""

import argparse
import csv
import json
import logging
import os
import re
import shutil
import sys
from pathlib import Path
from collections import defaultdict

from dotenv import load_dotenv
from tqdm import tqdm

from image_handler import download_image, process_image, make_filename
from searcher import find_image_candidates, quota_summary, get_available_key, QUOTA_PER_KEY

load_dotenv()

REQUIRED_COLUMNS = {'short description', 'manufacturer'}


def setup_logging(output_dir: Path):
    log_path = output_dir / 'run.log'
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s [%(levelname)s] %(message)s',
        handlers=[
            logging.FileHandler(log_path),
            logging.StreamHandler(sys.stdout),
        ]
    )

def load_progress(progress_file: Path) -> dict:
    """Returns {'completed_indices': set, 'cache': {cache_key: result_dict}}"""
    if progress_file.exists():
        with open(progress_file) as f:
            data = json.load(f)
        return {
            'completed_indices': set(data.get('completed_indices', [])),
            'cache': data.get('cache', {}),
        }
    return {'completed_indices': set(), 'cache': {}}

def save_progress(progress_file: Path, completed: set, cache: dict):
    with open(progress_file, 'w') as f:
        json.dump({
            'completed_indices': sorted(completed),
            'cache': cache,
        }, f)

def clean_manufacturer(value: str) -> str:
    value = value.strip()
    value = re.sub(r'\s*-\s*[A-Z0-9]{4,}$', '', value).strip()
    return value

def load_csv(input_path: Path) -> list[dict]:
    with open(input_path, newline='', encoding='utf-8-sig') as f:
        reader = csv.DictReader(f)
        raw_fieldnames = reader.fieldnames or []
        clean_fieldnames = [f.strip().lstrip('\ufeff').lower() for f in raw_fieldnames]

        missing = [c for c in REQUIRED_COLUMNS if c not in clean_fieldnames]
        if missing:
            print(f"Error: CSV missing required columns: {missing}")
            print(f"Found columns: {clean_fieldnames}")
            sys.exit(1)

        rows = []
        for row in reader:
            clean_row = {
                k.strip().lstrip('\ufeff').lower(): v.strip()
                for k, v in row.items()
            }
            rows.append(clean_row)

    if not rows:
        print("Error: CSV is empty")
        sys.exit(1)

    return rows

def deduplicate(rows: list[dict]) -> tuple[list[tuple], dict]:
    """
    Returns:
      unique_assets: list of (cache_key, manufacturer, description, first_row_index)
      key_to_indices: dict mapping cache_key -> [all row indices with that key]
    """
    key_to_indices = defaultdict(list)
    key_to_asset = {}

    for i, row in enumerate(rows):
        manufacturer = clean_manufacturer(row.get('manufacturer', ''))
        description = row.get('short description', '').strip()
        cache_key = f"{manufacturer.lower()}|||{description.lower()}"
        key_to_indices[cache_key].append(i)
        if cache_key not in key_to_asset:
            key_to_asset[cache_key] = (manufacturer, description)

    unique_assets = [
        (key, key_to_asset[key][0], key_to_asset[key][1], key_to_indices[key][0])
        for key in key_to_asset
    ]
    return unique_assets, dict(key_to_indices)

def process_asset(row_index: int, manufacturer: str, description: str,
                  images_dir: Path, max_candidates: int, delay: float,
                  quota_file: Path) -> dict:
    logger = logging.getLogger(__name__)
    base_result = {
        'image_filename': '',
        'image_url': '',
        'search_query': '',
        'status': 'not_found',
    }

    if not manufacturer.strip() or not description.strip():
        logger.warning(f"Row {row_index}: blank manufacturer or description, skipping")
        base_result['status'] = 'skipped_blank'
        return base_result

    try:
        candidates, query_used = find_image_candidates(
            manufacturer, description,
            max_candidates=max_candidates,
            delay=delay,
            quota_file=quota_file,
        )
        base_result['search_query'] = query_used
    except EnvironmentError as e:
        logger.error(str(e))
        sys.exit(1)
    except Exception as e:
        logger.error(f"Row {row_index}: search error: {e}")
        base_result['status'] = 'error'
        return base_result

    for candidate in candidates:
        url = candidate.get('url', '')
        if not url:
            continue
        logger.info(f"Row {row_index}: trying {url}")
        raw = download_image(url)
        if not raw:
            continue
        try:
            processed = process_image(raw)
        except ValueError as e:
            logger.warning(f"Row {row_index}: image rejected ({e}), trying next candidate")
            continue
        except Exception as e:
            logger.warning(f"Row {row_index}: processing error ({e}), trying next candidate")
            continue

        filename = make_filename(row_index, manufacturer, description)
        dest = images_dir / filename
        with open(dest, 'wb') as f:
            f.write(processed)
        logger.info(f"Row {row_index}: saved {filename}")
        return {
            'image_filename': filename,
            'image_url': url,
            'search_query': query_used,
            'status': 'found',
        }

    logger.warning(f"Row {row_index}: no usable image found for '{manufacturer} {description}'")
    return base_result


def main():
    parser = argparse.ArgumentParser(description='Find SAP-ready product images from a CSV.')
    parser.add_argument('input_csv', help='Path to input CSV file')
    parser.add_argument('--output', default='./output', help='Output directory (default: ./output)')
    parser.add_argument('--delay', type=float, default=1.0, help='Delay between API calls in seconds')
    parser.add_argument('--max-candidates', type=int, default=3, help='Image candidates to try per asset')
    parser.add_argument('--daily-limit', type=int, default=None,
                        help='Max searches per run (e.g. 50). Resumes next run automatically.')
    parser.add_argument('--resume', action='store_true', help='Resume from progress.json if present')
    parser.add_argument('--dry-run', action='store_true', help='Print queries only, no downloads')
    parser.add_argument('--quota', action='store_true', help='Show quota status and exit')
    args = parser.parse_args()

    output_dir = Path(args.output)
    images_dir = output_dir / 'images'
    quota_file = output_dir / 'quota.json'
    output_dir.mkdir(parents=True, exist_ok=True)
    images_dir.mkdir(exist_ok=True)

    setup_logging(output_dir)
    logger = logging.getLogger(__name__)

    # Quota status command
    if args.quota:
        print(quota_summary(quota_file))
        return

    input_path = Path(args.input_csv)
    if not input_path.exists():
        print(f"Error: input file not found: {input_path}")
        sys.exit(1)

    rows = load_csv(input_path)
    logger.info(f"Loaded {len(rows)} rows from {input_path}")

    # Deduplicate
    unique_assets, key_to_indices = deduplicate(rows)
    total_unique = len(unique_assets)
    logger.info(f"Unique assets to search: {total_unique} (from {len(rows)} total rows)")
    duplicates_saved = len(rows) - total_unique
    if duplicates_saved > 0:
        logger.info(f"Deduplication saved {duplicates_saved} searches")

    progress_file = output_dir / 'progress.json'
    progress = load_progress(progress_file) if args.resume else {'completed_indices': set(), 'cache': {}}
    completed = progress['completed_indices']
    search_cache = progress['cache']  # cache_key -> result dict

    if completed:
        logger.info(f"Resuming: {len(completed)} rows already completed")

    results_path = output_dir / 'results.csv'
    not_found_path = output_dir / 'not_found.csv'

    original_fields = list(rows[0].keys())
    extra_fields = ['image_filename', 'image_url', 'search_query', 'status']
    all_fields = original_fields + extra_fields

    all_results = []
    not_found_results = []
    searches_this_run = 0

    # --- Phase 1: Search unique assets ---
    pending_unique = [
        (key, mfr, desc, first_idx)
        for key, mfr, desc, first_idx in unique_assets
        if key not in search_cache
    ]
    logger.info(f"Unique assets not yet searched: {len(pending_unique)}")

    for cache_key, manufacturer, description, first_idx in tqdm(
        pending_unique, desc="Searching unique assets", unit="asset"
    ):
        if args.dry_run:
            from searcher import _build_queries
            queries = _build_queries(manufacturer, description)
            print(f"[UNIQUE] {queries[0]}")
            search_cache[cache_key] = {'status': 'dry_run'}
            continue

        # Check daily limit
        if args.daily_limit and searches_this_run >= args.daily_limit:
            logger.info(f"Daily limit of {args.daily_limit} searches reached. Run again to continue.")
            save_progress(progress_file, completed, search_cache)
            break

        # Check quota
        if not get_available_key(quota_file):
            logger.warning("All API keys exhausted for this month. Run again next month or add more keys.")
            logger.info(quota_summary(quota_file))
            save_progress(progress_file, completed, search_cache)
            break

        result = process_asset(
            first_idx, manufacturer, description,
            images_dir=images_dir,
            max_candidates=args.max_candidates,
            delay=args.delay,
            quota_file=quota_file,
        )
        search_cache[cache_key] = result
        searches_this_run += 1
        save_progress(progress_file, completed, search_cache)

    if args.dry_run:
        total_unique_shown = sum(1 for k in search_cache if search_cache[k].get('status') == 'dry_run')
        print(f"\nTotal unique searches needed: {total_unique}")
        print(f"Duplicate rows that will reuse cached images: {duplicates_saved}")
        return

    # --- Phase 2: Apply results to all rows ---
    logger.info("Applying results to all rows...")
    for i, row in enumerate(rows):
        if i in completed:
            continue

        manufacturer = clean_manufacturer(row.get('manufacturer', ''))
        description = row.get('short description', '').strip()
        cache_key = f"{manufacturer.lower()}|||{description.lower()}"

        result_row = dict(row)

        if cache_key not in search_cache:
            # This asset's search hasn't run yet (hit daily/quota limit)
            result_row.update({'image_filename': '', 'image_url': '', 'search_query': '', 'status': 'pending'})
        else:
            cached = search_cache[cache_key]
            if cached.get('status') == 'found':
                src_filename = cached['image_filename']
                new_filename = make_filename(i, manufacturer, description)
                src_path = images_dir / src_filename
                dst_path = images_dir / new_filename
                if src_path.exists() and not dst_path.exists():
                    shutil.copy2(src_path, dst_path)
                image_result = {**cached, 'image_filename': new_filename}
            else:
                image_result = cached.copy()
            result_row.update(image_result)

        all_results.append(result_row)
        if result_row.get('status') not in ('found',):
            not_found_results.append(result_row)

        completed.add(i)

    save_progress(progress_file, completed, search_cache)

    # Write outputs
    with open(results_path, 'w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=all_fields, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(all_results)

    with open(not_found_path, 'w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=all_fields, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(not_found_results)

    found   = sum(1 for r in all_results if r.get('status') == 'found')
    pending = sum(1 for r in all_results if r.get('status') == 'pending')

    logger.info(f"Done. {found}/{len(all_results)} images found.")
    if pending:
        logger.info(f"{pending} rows still pending — run again with --resume to continue.")
    logger.info(f"Results:   {results_path}")
    logger.info(f"Not found: {not_found_path}")
    logger.info(f"Images:    {images_dir}")
    logger.info(quota_summary(quota_file))


if __name__ == '__main__':
    main()
