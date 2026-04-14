#!/usr/bin/env python3
"""
Asset Image Finder
Reads a CSV with 'Short description' and 'Manufacturer' columns,
finds and downloads SAP-ready product images for each asset.
"""

import argparse
import csv
import hashlib
import logging
import os
import shutil
import sys
from pathlib import Path

from dotenv import load_dotenv
from tqdm import tqdm

from common import clean_manufacturer, deduplicate, load_csv_from_path
from cache import ImageCache
from image_handler import download_image, process_image, make_filename
from searcher import find_image_candidates

load_dotenv()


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


def make_run_id(input_path: Path, output_dir: Path) -> str:
    """Stable run ID from input file + output dir so --resume works."""
    key = f"{input_path.resolve()}|{output_dir.resolve()}"
    return hashlib.sha256(key.encode()).hexdigest()[:12]


def process_asset(row_index: int, manufacturer: str, description: str,
                  images_dir: Path, max_candidates: int, delay: float,
                  total_rows: int = 10000,
                  image_cache: ImageCache | None = None) -> dict:
    """
    Find, download, and process image for a single asset.
    Checks the persistent cache first if provided.
    Returns a result dict for CSV output.
    """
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

    # Check persistent cache
    if image_cache:
        hit = image_cache.lookup(manufacturer, description)
        if hit:
            filename = make_filename(row_index, manufacturer, description, total_rows)
            dest = images_dir / filename
            shutil.copy2(hit['cached_image_path'], dest)
            logger.info(f"Row {row_index}: cache hit, copied {filename}")
            return {
                'image_filename': filename,
                'image_url': hit['image_url'],
                'search_query': hit['search_query'],
                'status': 'found',
            }

    try:
        candidates, query_used = find_image_candidates(
            manufacturer, description,
            max_candidates=max_candidates,
            delay=delay,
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

        filename = make_filename(row_index, manufacturer, description, total_rows)
        dest = images_dir / filename
        with open(dest, 'wb') as f:
            f.write(processed)
        logger.info(f"Row {row_index}: saved {filename}")

        # Store in persistent cache
        if image_cache:
            image_cache.store(manufacturer, description, dest, url, query_used)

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
    parser.add_argument('--resume', action='store_true', help='Resume from progress checkpoint')
    parser.add_argument('--dry-run', action='store_true', help='Print queries only, no downloads')
    parser.add_argument('--no-cache', action='store_true', help='Skip the persistent image cache')
    parser.add_argument('--clear-cache', action='store_true', help='Clear the image cache and exit')
    args = parser.parse_args()

    # Handle --clear-cache before anything else
    if args.clear_cache:
        cache_dir = Path(__file__).parent / 'cache'
        if cache_dir.exists():
            shutil.rmtree(cache_dir)
            print(f"Cache cleared: {cache_dir}")
        else:
            print("No cache to clear.")
        return

    output_dir = Path(args.output)
    images_dir = output_dir / 'images'
    output_dir.mkdir(parents=True, exist_ok=True)
    images_dir.mkdir(exist_ok=True)

    setup_logging(output_dir)
    logger = logging.getLogger(__name__)

    # Initialize persistent cache (used for both image cache and run progress)
    image_cache = None
    if not args.no_cache:
        image_cache = ImageCache()
        stats = image_cache.stats()
        if stats['entries']:
            logger.info(f"Image cache: {stats['entries']} items, {stats['size_mb']} MB")

    input_path = Path(args.input_csv)
    if not input_path.exists():
        print(f"Error: input file not found: {input_path}")
        sys.exit(1)

    rows, fieldnames = load_csv_from_path(input_path)
    total_rows = len(rows)
    logger.info(f"Loaded {total_rows} rows from {input_path}")

    # Deduplicate — search once per unique (manufacturer, description) pair
    unique_assets, key_to_indices = deduplicate(rows)
    duplicates_saved = total_rows - len(unique_assets)
    if duplicates_saved:
        logger.info(f"Deduplicated: {len(unique_assets)} unique assets ({duplicates_saved} duplicates will reuse results)")

    # Run progress via SQLite (replaces JSON progress file)
    run_id = make_run_id(input_path, output_dir)
    completed = set()
    if args.resume and image_cache:
        completed = image_cache.load_progress(run_id)
        if completed:
            logger.info(f"Resuming: {len(completed)} unique assets already completed")
    elif not args.resume and image_cache:
        image_cache.clear_progress(run_id)

    results_path = output_dir / 'results.csv'
    not_found_path = output_dir / 'not_found.csv'

    extra_fields = ['image_filename', 'image_url', 'search_query', 'status']
    all_fields = fieldnames + [f for f in extra_fields if f not in fieldnames]

    # Phase 1: Search once per unique asset
    search_cache = {}  # cache_key -> image_result dict

    if args.dry_run:
        from searcher import _build_queries
        for cache_key, mfr, desc in unique_assets:
            queries = _build_queries(mfr, desc)
            row_indices = key_to_indices[cache_key]
            print(f"Rows {row_indices}: {queries[0]}")
        return

    for idx, (cache_key, mfr, desc) in enumerate(tqdm(unique_assets, desc="Searching unique assets", unit="asset")):
        if cache_key in completed:
            logger.info(f"Asset '{mfr} — {desc}': already completed, skipping search")
            search_cache[cache_key] = {
                'image_filename': '', 'image_url': '',
                'search_query': '', 'status': 'skipped_resume',
            }
            # If the image is in the persistent cache, we'll pick it up in Phase 2
            continue

        first_row_idx = key_to_indices[cache_key][0]
        image_result = process_asset(
            first_row_idx, mfr, desc,
            images_dir=images_dir,
            max_candidates=args.max_candidates,
            delay=args.delay,
            total_rows=total_rows,
            image_cache=image_cache,
        )
        search_cache[cache_key] = image_result

        if image_cache:
            image_cache.mark_completed(run_id, cache_key)
        completed.add(cache_key)

    # Phase 2: Fan out results to all rows, writing CSV incrementally
    results_file = open(results_path, 'w', newline='', encoding='utf-8')
    not_found_file = open(not_found_path, 'w', newline='', encoding='utf-8')
    results_writer = csv.DictWriter(results_file, fieldnames=all_fields, extrasaction='ignore')
    not_found_writer = csv.DictWriter(not_found_file, fieldnames=all_fields, extrasaction='ignore')
    results_writer.writeheader()
    not_found_writer.writeheader()

    found_count = 0
    error_count = 0
    skipped_count = 0
    not_found_count = 0

    try:
        for i, row in enumerate(rows):
            mfr = clean_manufacturer(row.get('manufacturer', ''))
            desc = row.get('short description', '').strip()
            cache_key = f"{mfr.lower()}|||{desc.lower()}"

            result_row = dict(row)
            cached = search_cache.get(cache_key, {})

            if cached.get('status') == 'found' and cached.get('image_filename'):
                new_filename = make_filename(i, mfr, desc, total_rows)
                src_path = images_dir / cached['image_filename']
                dst_path = images_dir / new_filename
                if src_path.exists() and not dst_path.exists() and new_filename != cached['image_filename']:
                    shutil.copy2(src_path, dst_path)
                result_row.update({**cached, 'image_filename': new_filename})
            elif cached.get('status') == 'skipped_resume' and image_cache:
                # Resumed asset — try to recover from persistent image cache
                hit = image_cache.lookup(mfr, desc)
                if hit:
                    new_filename = make_filename(i, mfr, desc, total_rows)
                    dest = images_dir / new_filename
                    if not dest.exists():
                        shutil.copy2(hit['cached_image_path'], dest)
                    result_row.update({
                        'image_filename': new_filename,
                        'image_url': hit['image_url'],
                        'search_query': hit['search_query'],
                        'status': 'found',
                    })
                else:
                    result_row.update(cached)
            else:
                result_row.update(cached)

            # Write row immediately
            results_writer.writerow(result_row)
            results_file.flush()

            status = result_row.get('status', '')
            if status == 'found':
                found_count += 1
            elif status == 'error':
                error_count += 1
                not_found_writer.writerow(result_row)
            elif status.startswith('skipped'):
                skipped_count += 1
            elif status == 'not_found':
                not_found_count += 1
                not_found_writer.writerow(result_row)
    finally:
        results_file.close()
        not_found_file.close()

    logger.info(f"Done. {found_count}/{total_rows} images found.")
    if duplicates_saved:
        logger.info(f"Deduplication saved {duplicates_saved} redundant API calls.")
    if error_count:
        logger.warning(f"Errors: {error_count} rows failed during search/download.")
    if skipped_count:
        logger.info(f"Skipped: {skipped_count} rows (blank fields or resumed).")
    if not_found_count:
        logger.info(f"Not found: {not_found_count} rows had no usable image.")
    if image_cache:
        stats = image_cache.stats()
        logger.info(f"Image cache: {stats['entries']} items, {stats['size_mb']} MB")
    logger.info(f"Results: {results_path}")
    logger.info(f"Not found CSV: {not_found_path}")
    logger.info(f"Images: {images_dir}")


if __name__ == '__main__':
    main()
