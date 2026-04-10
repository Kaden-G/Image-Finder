#!/usr/bin/env python3
"""
Asset Image Finder — Web UI
Run with: python app.py
Then open http://localhost:5000 in your browser.
"""

import csv
import io
import json
import os
import re
import shutil
import sys
import threading
import time
import uuid
import zipfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from flask import Flask, jsonify, render_template, request, send_file, session

# Make sure sibling modules are importable
sys.path.insert(0, str(Path(__file__).parent))
from image_handler import download_image, make_filename, process_image
from searcher import _build_queries, _should_reject

app = Flask(__name__)
app.secret_key = os.urandom(24)

JOBS: dict[str, dict] = {}   # job_id -> job state
JOBS_LOCK = threading.Lock()

REQUIRED_COLUMNS = {'short description', 'manufacturer'}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def clean_manufacturer(value: str) -> str:
    value = value.strip()
    value = re.sub(r'\s*-\s*[A-Z0-9]{4,}$', '', value).strip()
    return value


def load_csv_bytes(data: bytes) -> tuple[list[dict], list[str]]:
    text = data.decode('utf-8-sig')
    reader = csv.DictReader(io.StringIO(text))
    raw_fieldnames = reader.fieldnames or []
    clean_fieldnames = [f.strip().lstrip('\ufeff').lower() for f in raw_fieldnames]
    missing = [c for c in REQUIRED_COLUMNS if c not in clean_fieldnames]
    if missing:
        raise ValueError(f"CSV missing required columns: {missing}. Found: {clean_fieldnames}")
    rows = []
    for row in reader:
        clean_row = {k.strip().lstrip('\ufeff').lower(): v.strip() for k, v in row.items()}
        rows.append(clean_row)
    return rows, clean_fieldnames


def deduplicate(rows):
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


def search_serpapi_web(query: str, api_key: str, max_results: int = 3) -> list[dict]:
    import requests as req
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    url = "https://serpapi.com/search"
    params = {'api_key': api_key, 'engine': 'google_images', 'q': query, 'num': max_results}
    try:
        resp = req.get(url, params=params, timeout=15, verify=False)
        resp.raise_for_status()
        items = resp.json().get('images_results', [])[:max_results]
        return [{
            'url': item.get('original', ''),
            'title': item.get('title', ''),
            'width': item.get('original_width', 0),
            'height': item.get('original_height', 0),
        } for item in items]
    except Exception as e:
        return []


def find_candidates(mfr, desc, api_key, max_candidates=3):
    queries = _build_queries(mfr, desc)
    results = []
    for query in queries:
        results = search_serpapi_web(query, api_key, max_candidates * 2)
        time.sleep(0.5)
        filtered = [
            r for r in results
            if not _should_reject(r['url'], r['title'])
            and r.get('width', 0) >= 400
            and r.get('height', 0) >= 300
        ]
        if filtered:
            return filtered[:max_candidates], query
    return results[:max_candidates], queries[-1]


# ---------------------------------------------------------------------------
# Background job runner
# ---------------------------------------------------------------------------

def run_job(job_id: str, rows: list[dict], fieldnames: list[str],
            api_key: str, max_candidates: int, images_dir: Path):

    def log(msg):
        with JOBS_LOCK:
            JOBS[job_id]['log'].append(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}")

    def update(**kwargs):
        with JOBS_LOCK:
            JOBS[job_id].update(kwargs)

    try:
        unique_assets, key_to_indices = deduplicate(rows)
        total_unique = len(unique_assets)
        total_rows = len(rows)
        duplicates_saved = total_rows - total_unique

        log(f"Loaded {total_rows} rows — {total_unique} unique assets ({duplicates_saved} duplicates skipped)")
        update(total=total_unique, processed=0, status='running')

        search_cache = {}  # cache_key -> result

        for idx, (cache_key, mfr, desc) in enumerate(unique_assets):
            with JOBS_LOCK:
                if JOBS[job_id].get('cancelled'):
                    log("Job cancelled by user.")
                    update(status='cancelled')
                    return

            log(f"Searching: {mfr} — {desc}")
            candidates, query_used = find_candidates(mfr, desc, api_key, max_candidates)

            result = {
                'image_filename': '',
                'image_url': '',
                'search_query': query_used,
                'status': 'not_found',
            }

            # Try each candidate
            first_row_idx = key_to_indices[cache_key][0]
            for candidate in candidates:
                url = candidate.get('url', '')
                if not url:
                    continue
                raw = download_image(url)
                if not raw:
                    continue
                try:
                    processed = process_image(raw)
                except Exception:
                    continue
                filename = make_filename(first_row_idx, mfr, desc)
                dest = images_dir / filename
                with open(dest, 'wb') as f:
                    f.write(processed)
                result = {
                    'image_filename': filename,
                    'image_url': url,
                    'search_query': query_used,
                    'status': 'found',
                }
                log(f"  ✓ Found image for {desc}")
                break
            else:
                log(f"  ✗ No image found for {desc}")

            search_cache[cache_key] = result
            update(processed=idx + 1)

        # Apply cache to all rows
        extra_fields = ['image_filename', 'image_url', 'search_query', 'status']
        all_fields = fieldnames + [f for f in extra_fields if f not in fieldnames]
        all_results = []

        for i, row in enumerate(rows):
            mfr = clean_manufacturer(row.get('manufacturer', ''))
            desc = row.get('short description', '').strip()
            cache_key = f"{mfr.lower()}|||{desc.lower()}"
            result_row = dict(row)
            cached = search_cache.get(cache_key, {})

            if cached.get('status') == 'found':
                src_filename = cached['image_filename']
                new_filename = make_filename(i, mfr, desc)
                src_path = images_dir / src_filename
                dst_path = images_dir / new_filename
                if src_path.exists() and not dst_path.exists():
                    shutil.copy2(src_path, dst_path)
                result_row.update({**cached, 'image_filename': new_filename})
            else:
                result_row.update(cached)

            all_results.append(result_row)

        # Write results.csv
        results_csv_path = images_dir.parent / 'results.csv'
        with open(results_csv_path, 'w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=all_fields, extrasaction='ignore')
            writer.writeheader()
            writer.writerows(all_results)

        found = sum(1 for r in all_results if r.get('status') == 'found')
        log(f"Complete — {found}/{total_rows} images found.")

        # Build preview data (first 50 results)
        preview = []
        for r in all_results[:50]:
            img_file = r.get('image_filename', '')
            preview.append({
                'description': r.get('short description', ''),
                'manufacturer': r.get('manufacturer', ''),
                'status': r.get('status', ''),
                'filename': img_file,
            })

        update(
            status='complete',
            found=found,
            total_rows=total_rows,
            preview=preview,
            results_csv=str(results_csv_path),
            images_dir=str(images_dir),
        )

    except Exception as e:
        log(f"Fatal error: {e}")
        update(status='error', error=str(e))


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.route('/')
def index():
    return render_template('index.html')


@app.route('/start', methods=['POST'])
def start_job():
    api_key = request.form.get('api_key', '').strip()
    max_candidates = int(request.form.get('max_candidates', 3))
    csv_file = request.files.get('csv_file')

    if not api_key:
        return jsonify({'error': 'SerpAPI key is required.'}), 400
    if not csv_file:
        return jsonify({'error': 'Please upload a CSV file.'}), 400

    try:
        rows, fieldnames = load_csv_bytes(csv_file.read())
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        return jsonify({'error': f'Could not read CSV: {e}'}), 400

    job_id = str(uuid.uuid4())[:8]
    output_dir = Path(f'output/job_{job_id}')
    images_dir = output_dir / 'images'
    images_dir.mkdir(parents=True, exist_ok=True)

    with JOBS_LOCK:
        JOBS[job_id] = {
            'status': 'starting',
            'log': [],
            'processed': 0,
            'total': len(rows),
            'found': 0,
            'total_rows': len(rows),
            'preview': [],
            'cancelled': False,
        }

    thread = threading.Thread(
        target=run_job,
        args=(job_id, rows, fieldnames, api_key, max_candidates, images_dir),
        daemon=True,
    )
    thread.start()

    return jsonify({'job_id': job_id})


@app.route('/status/<job_id>')
def job_status(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if not job:
        return jsonify({'error': 'Job not found'}), 404
    return jsonify(job)


@app.route('/cancel/<job_id>', methods=['POST'])
def cancel_job(job_id):
    with JOBS_LOCK:
        if job_id in JOBS:
            JOBS[job_id]['cancelled'] = True
    return jsonify({'ok': True})


@app.route('/download/csv/<job_id>')
def download_csv(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id, {})
    path = job.get('results_csv')
    if not path or not Path(path).exists():
        return 'File not found', 404
    return send_file(path, as_attachment=True, download_name='results.csv')


@app.route('/download/images/<job_id>')
def download_images(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id, {})
    images_dir = job.get('images_dir')
    if not images_dir or not Path(images_dir).exists():
        return 'Images not found', 404

    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        for img in Path(images_dir).glob('*.jpg'):
            zf.write(img, img.name)
    zip_buf.seek(0)
    return send_file(zip_buf, as_attachment=True, download_name='images.zip',
                     mimetype='application/zip')


@app.route('/image/<job_id>/<filename>')
def serve_image(job_id, filename):
    with JOBS_LOCK:
        job = JOBS.get(job_id, {})
    images_dir = job.get('images_dir')
    if not images_dir:
        return 'Not found', 404
    path = Path(images_dir) / filename
    if not path.exists():
        return 'Not found', 404
    return send_file(str(path), mimetype='image/jpeg')


if __name__ == '__main__':
    print("\n  Asset Image Finder")
    print("  Open http://localhost:5000 in your browser\n")
    app.run(debug=False, port=5000)
