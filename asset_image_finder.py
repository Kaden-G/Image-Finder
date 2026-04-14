#!/usr/bin/env python3
"""
Asset Image Finder
Reads a CSV with 'Short description' and 'Manufacturer' columns,
finds and downloads SAP-ready product images for each asset.
"""

import argparse
import csv
import json
import logging
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from tqdm import tqdm

from common import clean_manufacturer, load_csv_from_path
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

def load_progress(progress_file: Path) -> set:
    if progress_file.exists():
        with open(progress_file) as f:
            return set(json.load(f).get('completed_indices', []))
    return set()

def save_progress(progress_file: Path, completed: set):
    with open(progress_file, 'w') as f:
        json.dump({'completed_indices': sorted(completed)}, f)

def load_previous_results(results_path: Path) -> dict[int, dict]:
    """Load previously saved results.csv into a dict keyed by row index."""
    if not results_path.exists():
        return {}
    previous = {}
    with open(results_path, newline='', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for row in reader:
            filename = row.get('image_filename', '')
            # Extract row index from filename prefix (e.g. "0042_...")
            if filename and filename.split('_')[0].isdigit():
                idx = int(filename.split('_')[0])
                previous[idx] = row
    return previous

def process_asset(row_index: int, manufacturer: str, description: str,
                  images_dir: Path, max_candidates: int, delay: float) -> dict:
    """
    Find, download, and process image for a single asset.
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
    parser.add_argument('--resume', action='store_true', help='Resume from progress.json if present')
    parser.add_argument('--dry-run', action='store_true', help='Print queries only, no downloads')
    args = parser.parse_args()

    output_dir = Path(args.output)
    images_dir = output_dir / 'images'
    output_dir.mkdir(parents=True, exist_ok=True)
    images_dir.mkdir(exist_ok=True)

    setup_logging(output_dir)
    logger = logging.getLogger(__name__)

    input_path = Path(args.input_csv)
    if not input_path.exists():
        print(f"Error: input file not found: {input_path}")
        sys.exit(1)

    rows, fieldnames = load_csv_from_path(input_path)
    logger.info(f"Loaded {len(rows)} rows from {input_path}")

    progress_file = output_dir / 'progress.json'
    completed = load_progress(progress_file) if args.resume else set()

    results_path = output_dir / 'results.csv'
    not_found_path = output_dir / 'not_found.csv'

    # When resuming, load previous results so we can produce a complete output
    previous_results = {}
    if args.resume and completed:
        logger.info(f"Resuming: {len(completed)} rows already completed")
        previous_results = load_previous_results(results_path)

    extra_fields = ['image_filename', 'image_url', 'search_query', 'status']
    all_fields = fieldnames + [f for f in extra_fields if f not in fieldnames]

    all_results = []
    not_found_results = []

    for i, row in enumerate(tqdm(rows, desc="Processing assets", unit="asset")):
        manufacturer = clean_manufacturer(row.get('manufacturer', ''))
        description = row.get('short description', '').strip()

        if args.dry_run:
            from searcher import _build_queries
            queries = _build_queries(manufacturer, description)
            print(f"Row {i:04d}: {queries[0]}")
            continue

        if i in completed:
            logger.info(f"Row {i}: already completed, skipping")
            # Include previous result in output so the CSV is complete
            if i in previous_results:
                all_results.append(previous_results[i])
            else:
                result_row = dict(row)
                result_row.update({'image_filename': '', 'image_url': '',
                                   'search_query': '', 'status': 'skipped_resume'})
                all_results.append(result_row)
            continue

        result_row = dict(row)
        image_result = process_asset(
            i, manufacturer, description,
            images_dir=images_dir,
            max_candidates=args.max_candidates,
            delay=args.delay,
        )
        result_row.update(image_result)
        all_results.append(result_row)

        if image_result['status'] != 'found':
            not_found_results.append(result_row)

        completed.add(i)
        save_progress(progress_file, completed)

    if args.dry_run:
        return

    with open(results_path, 'w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=all_fields, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(all_results)

    with open(not_found_path, 'w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=all_fields, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(not_found_results)

    found = sum(1 for r in all_results if r['status'] == 'found')
    logger.info(f"Done. {found}/{len(all_results)} images found.")
    logger.info(f"Results: {results_path}")
    logger.info(f"Not found: {not_found_path} ({len(not_found_results)} rows)")
    logger.info(f"Images: {images_dir}")


if __name__ == '__main__':
    main()
