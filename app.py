#!/usr/bin/env python3
"""
Asset Image Finder — Web UI
Run with: python app.py
Then open http://localhost:5050 in your browser.
"""

import csv
import io
import os
import shutil
import sys
import tempfile
import threading
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

from flask import Flask, after_this_request, jsonify, render_template, request, send_file
from werkzeug.utils import secure_filename

# Make sure sibling modules are importable
sys.path.insert(0, str(Path(__file__).parent))
from cache import ImageCache
from common import clean_manufacturer, load_csv_from_bytes, deduplicate
from csv_to_xlsx import build_xlsx
from image_handler import download_image, make_filename, process_image
from searcher import find_image_candidates

from dotenv import load_dotenv
load_dotenv()

_image_cache = ImageCache()

app = Flask(__name__)
app.secret_key = os.urandom(24)
# Cap uploads at 50 MB. A typical 10K-row asset CSV is ~5 MB, so this is a
# generous ceiling that still prevents OOM from an accidental 500 MB upload.
app.config['MAX_CONTENT_LENGTH'] = 50 * 1024 * 1024

JOBS: dict[str, dict] = {}   # job_id -> job state
JOBS_LOCK = threading.Lock()
MAX_JOBS = 20  # keep at most this many completed jobs in memory


@app.errorhandler(413)
def _request_too_large(e):
    return jsonify({'error': 'Upload too large (50 MB max). Split your CSV into smaller files.'}), 413


# ---------------------------------------------------------------------------
# Background job runner
# ---------------------------------------------------------------------------

def _cleanup_old_jobs():
    """Remove oldest completed/cancelled/error jobs when we exceed MAX_JOBS."""
    with JOBS_LOCK:
        finished = [(jid, j) for jid, j in JOBS.items()
                     if j.get('status') in ('complete', 'error', 'cancelled')]
        if len(finished) <= MAX_JOBS:
            return
        to_remove = finished[:len(finished) - MAX_JOBS]
        for jid, _ in to_remove:
            del JOBS[jid]


def run_job(job_id: str, rows: list[dict], fieldnames: list[str],
            max_candidates: int, images_dir: Path,
            provider: str = 'serp',
            serp_key: str | None = None,
            google_key: str | None = None,
            google_cse: str | None = None):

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

            # Check persistent cache first
            first_row_idx = key_to_indices[cache_key][0]
            hit = _image_cache.lookup(mfr, desc)
            if hit:
                filename = make_filename(first_row_idx, mfr, desc, total_rows)
                dest = images_dir / filename
                shutil.copy2(hit['cached_image_path'], dest)
                result = {
                    'image_filename': filename,
                    'image_url': hit['image_url'],
                    'search_query': hit['search_query'],
                    'status': 'found',
                }
                log(f"  ✓ Cache hit for {desc}")
                search_cache[cache_key] = result
                update(processed=idx + 1)
                continue

            log(f"Searching: {mfr} — {desc}")
            try:
                candidates, query_used = find_image_candidates(
                    mfr, desc, max_candidates=max_candidates, delay=0.5,
                    serp_key=serp_key,
                    google_key=google_key,
                    google_cse=google_cse,
                    prefer=provider,
                )
            except EnvironmentError as e:
                log(f"  ✗ API error: {e}")
                update(status='error', error=str(e))
                return
            except Exception as e:
                log(f"  ✗ Search failed: {e}")
                candidates, query_used = [], ''

            result = {
                'image_filename': '',
                'image_url': '',
                'search_query': query_used,
                'status': 'not_found',
            }

            # Try each candidate
            for candidate in candidates:
                url = candidate.get('url', '')
                if not url:
                    continue
                raw = download_image(url)
                if not raw:
                    continue
                try:
                    processed = process_image(raw)
                except ValueError as e:
                    log(f"  ⚠ Image rejected ({e}), trying next")
                    continue
                except Exception as e:
                    log(f"  ⚠ Image processing error ({type(e).__name__}: {e}), trying next")
                    continue
                filename = make_filename(first_row_idx, mfr, desc, total_rows)
                dest = images_dir / filename
                with open(dest, 'wb') as f:
                    f.write(processed)
                result = {
                    'image_filename': filename,
                    'image_url': url,
                    'search_query': query_used,
                    'status': 'found',
                }
                _image_cache.store(mfr, desc, dest, url, query_used)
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
                new_filename = make_filename(i, mfr, desc, total_rows)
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
    finally:
        _cleanup_old_jobs()


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.route('/')
def index():
    return render_template('index.html')

def valid_key(val):
    return bool(val and 'your_' not in val.lower())


@app.route('/keys-configured')
def keys_configured():
    """Tell the frontend whether any search API keys are already set server-side.
    Used so users who configured .env don't have to paste a key in the UI."""
    has_google = valid_key(os.getenv('GOOGLE_API_KEY')) and valid_key(os.getenv('GOOGLE_CSE_ID'))
    has_serp = valid_key(os.getenv('SERPAPI_KEY'))
    return jsonify({
        'google': has_google,
        'serp': has_serp,
        'any': has_google or has_serp,
    })


@app.route('/start', methods=['POST'])
def start_job():
    provider = request.form.get('api_provider', 'serp').strip().lower()
    if provider not in ('serp', 'google'):
        return jsonify({'error': f'Unknown provider: {provider}'}), 400

    serp_key   = request.form.get('serp_key', '').strip()
    google_key = request.form.get('google_key', '').strip()
    google_cse = request.form.get('google_cse', '').strip()
    max_candidates = int(request.form.get('max_candidates', 3))
    csv_file = request.files.get('csv_file')

    if not csv_file:
        return jsonify({'error': 'Please upload a CSV file.'}), 400

    # Resolve whether the selected provider has usable credentials, either from
    # the form or the .env. We do NOT mutate os.environ — keys are passed per-job
    # so concurrent users can't clobber each other's credentials.
    env_google_key = os.getenv('GOOGLE_API_KEY')
    env_google_cse = os.getenv('GOOGLE_CSE_ID')
    env_serp_key   = os.getenv('SERPAPI_KEY')

    if provider == 'serp':
        if not valid_key(serp_key) and not valid_key(env_serp_key):
            return jsonify({'error': 'SerpAPI requires an API key. Paste one in the form or set SERPAPI_KEY in .env.'}), 400
    else:  # google
        effective_key = google_key if valid_key(google_key) else env_google_key
        effective_cse = google_cse if valid_key(google_cse) else env_google_cse
        if not valid_key(effective_key) or not valid_key(effective_cse):
            return jsonify({'error': 'Google Custom Search requires both an API key and a Custom Search Engine ID. Paste them in the form or set GOOGLE_API_KEY + GOOGLE_CSE_ID in .env.'}), 400

    try:
        rows, fieldnames = load_csv_from_bytes(csv_file.read())
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        return jsonify({'error': f'Could not read CSV: {e}'}), 400

    job_id = str(uuid.uuid4())[:8]
    output_dir = Path(f'output/job_{job_id}')
    images_dir = output_dir / 'images'
    images_dir.mkdir(parents=True, exist_ok=True)

    # Remember the uploaded filename so downloads can be named after it
    # (`Sunnyvale_Assets_with-images_<job_id>.csv` instead of always `results.csv`).
    # secure_filename also strips path separators and unsafe chars.
    original_name = secure_filename(csv_file.filename or '') or 'upload.csv'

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
            'original_filename': original_name,
        }

    thread = threading.Thread(
        target=run_job,
        args=(job_id, rows, fieldnames, max_candidates, images_dir),
        kwargs={
            'provider':   provider,
            'serp_key':   serp_key   if valid_key(serp_key)   else None,
            'google_key': google_key if valid_key(google_key) else None,
            'google_cse': google_cse if valid_key(google_cse) else None,
        },
        daemon=True,
    )
    thread.start()

    return jsonify({'job_id': job_id})


@app.route('/status/<job_id>')
def job_status(job_id):
    since = request.args.get('since', 0, type=int)
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if not job:
        return jsonify({'error': 'Job not found'}), 404

    # Send only new log lines since the client's last poll
    response = dict(job)
    full_log = response.get('log', [])
    response['log'] = full_log[since:]
    response['log_offset'] = len(full_log)
    return jsonify(response)


@app.route('/cancel/<job_id>', methods=['POST'])
def cancel_job(job_id):
    with JOBS_LOCK:
        if job_id in JOBS:
            JOBS[job_id]['cancelled'] = True
    return jsonify({'ok': True})


def _download_name(job: dict, job_id: str, suffix: str, ext: str) -> str:
    """Build a download filename like `<original-stem>_<suffix>_<job_id>.<ext>`.
    Keeps repeated downloads distinguishable in the user's Downloads folder.
    """
    stem = Path(job.get('original_filename', '')).stem or 'asset-image-finder'
    return f"{stem}_{suffix}_{job_id}.{ext}"


def _no_store(response):
    """Prevent the browser from caching a download response."""
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.route('/download/csv/<job_id>')
def download_csv(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id, {})
    path = job.get('results_csv')
    if not path or not Path(path).exists():
        return 'File not found', 404
    return _no_store(send_file(
        path,
        as_attachment=True,
        download_name=_download_name(job, job_id, 'with-images', 'csv'),
    ))


@app.route('/download/images/<job_id>')
def download_images(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id, {})
    images_dir = job.get('images_dir')
    if not images_dir or not Path(images_dir).exists():
        return 'Images not found', 404

    # Write ZIP to a temp file instead of RAM (streaming keeps us safe on
    # 10K-image exports that would otherwise blow the heap).
    tmp = tempfile.NamedTemporaryFile(suffix='.zip', delete=False)
    tmp_name = tmp.name
    try:
        with zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED) as zf:
            for img in Path(images_dir).glob('*.jpg'):
                zf.write(img, img.name)
        tmp.close()
    except Exception:
        tmp.close()
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise

    # Remove the temp ZIP after the response is fully sent so we don't leak
    # disk space on repeated downloads.
    @after_this_request
    def _cleanup_zip(response):
        try:
            os.unlink(tmp_name)
        except OSError:
            pass  # may be briefly held by Windows; OS will reclaim
        return response

    return _no_store(send_file(
        tmp_name,
        as_attachment=True,
        download_name=_download_name(job, job_id, 'images', 'zip'),
        mimetype='application/zip',
    ))


@app.route('/download/xlsx/<job_id>')
def download_xlsx(job_id):
    """Build an .xlsx with embedded images on-demand from this job's
    results.csv + images/ folder. Generating lazily keeps run_job fast
    and avoids openpyxl's per-row memory overhead for users who only
    want the raw CSV + ZIP.
    """
    with JOBS_LOCK:
        job = JOBS.get(job_id, {})
    csv_path = job.get('results_csv')
    images_dir = job.get('images_dir')
    if not csv_path or not Path(csv_path).exists():
        return 'Results CSV not found', 404
    if not images_dir or not Path(images_dir).exists():
        return 'Images folder not found', 404

    tmp = tempfile.NamedTemporaryFile(suffix='.xlsx', delete=False)
    tmp_name = tmp.name
    tmp.close()
    try:
        build_xlsx(Path(csv_path), Path(images_dir), Path(tmp_name))
    except (FileNotFoundError, ValueError) as e:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        return f'Could not build workbook: {e}', 500
    except Exception as e:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        return f'Workbook generation failed: {e}', 500

    @after_this_request
    def _cleanup_xlsx(response):
        try:
            os.unlink(tmp_name)
        except OSError:
            pass  # Windows may briefly hold the handle; OS will reclaim
        return response

    return _no_store(send_file(
        tmp_name,
        as_attachment=True,
        download_name=_download_name(job, job_id, 'with-images', 'xlsx'),
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    ))


@app.route('/image/<job_id>/<filename>')
def serve_image(job_id, filename):
    with JOBS_LOCK:
        job = JOBS.get(job_id, {})
    images_dir = job.get('images_dir')
    if not images_dir:
        return 'Not found', 404
    safe_dir = Path(images_dir).resolve()
    path = (safe_dir / filename).resolve()
    if not path.is_relative_to(safe_dir) or not path.exists():
        return 'Not found', 404
    return send_file(str(path), mimetype='image/jpeg')


if __name__ == '__main__':
    print("\n  Asset Image Finder")
    print("  Open http://localhost:5050 in your browser\n")
    app.run(debug=False, port=5050)
