# Asset Image Finder

Finds and downloads SAP-ready product identification images from a CSV asset list. Available as a CLI tool or a web UI. Built to handle large inventories (10K+ rows) with deduplication, persistent caching, and crash-safe output.

## Output Spec
- Format: JPEG, quality 85
- Dimensions: 800x600 px, white-padded, aspect ratio preserved
- Color space: sRGB
- Naming: `0042_cisco_catalyst-2960-switch.jpg` (width adapts to row count)

> **SAP note:** 800x600 (4:3) is the default. Verify your SAP instance's image field
> constraints before bulk import — some modules use 1:1 square thumbnails or cap file size.
> Adjust `quality=85` in `image_handler.py` if needed.

## Setup

### 1. Install dependencies
```bash
pip install -r requirements.txt
```

### 2. Get a search API key

**Option A — Google Custom Search API (free, recommended)**
1. Go to https://console.cloud.google.com/apis/credentials → Create API Key
2. Enable the **Custom Search API** at https://console.cloud.google.com/apis/library
3. Go to https://programmablesearchengine.google.com/ → New Search Engine
   - Set "Search the entire web" = ON
   - Copy the Search Engine ID (CSE ID)
4. Free tier: **100 queries/day** (~33 assets at 3 candidates each)

**Option B — SerpAPI (fallback)**
1. Get a key at https://serpapi.com/
2. Free tier: **100 searches/month**

If both are configured, Google CSE takes priority.

### 3. Configure your .env
```bash
cp .env.example .env
# Edit .env and fill in your keys
```

### 4. Prepare your CSV
Your CSV must have at minimum these two columns (exact names):
- `Short description`
- `Manufacturer`

Any other columns are passed through unchanged to `results.csv`.

## Usage

### CLI

```bash
# Basic run
python asset_image_finder.py assets.csv

# Custom output directory
python asset_image_finder.py assets.csv --output ./my-output

# Adjust rate limiting (e.g. slower for large batches)
python asset_image_finder.py assets.csv --delay 2.0

# Resume an interrupted run
python asset_image_finder.py assets.csv --resume

# Dry run — print queries only, no downloads
python asset_image_finder.py assets.csv --dry-run

# Skip the persistent cache for this run
python asset_image_finder.py assets.csv --no-cache

# Clear the image cache
python asset_image_finder.py assets.csv --clear-cache
```

### Web UI

```bash
python app.py
# Open http://localhost:5050 in your browser
```

The web UI supports drag-and-drop CSV upload, live progress tracking, image preview, and bulk download of results as CSV or ZIP. You can provide an API key in the form or configure it in `.env`.

### Excel Export

After a CLI run, convert results into an Excel file with embedded image thumbnails:

```bash
python csv_to_xlsx.py
python csv_to_xlsx.py --csv output/results.csv --images output/images --out output/assets_with_images.xlsx
```

## Output Files

| File | Description |
|---|---|
| `output/images/` | Processed SAP-ready `.jpg` files |
| `output/results.csv` | All rows + image_filename, image_url, search_query, status |
| `output/not_found.csv` | Rows where no image was found |
| `output/run.log` | Full processing log |

## Image Cache

Found images are stored in a persistent local cache (`cache/`). When you run a new CSV next month that contains the same items, cached images are reused instantly with zero API calls.

```bash
# View cache stats (printed at start/end of each run)
# Image cache: 42 items, 3.2 MB

# Clear the cache
python asset_image_finder.py assets.csv --clear-cache

# Skip the cache for one run
python asset_image_finder.py assets.csv --no-cache
```

The cache is shared between the CLI and web UI.

## Scaling

The tool is designed for large inventories:

- **Deduplication** — duplicate (manufacturer, description) pairs are searched once; results are copied to all matching rows
- **Persistent cache** — images found in previous runs are reused across sessions
- **Crash-safe output** — `results.csv` is written row-by-row, so a crash at row 9,999 still preserves 9,999 rows
- **Resume** — `--resume` picks up where the last run left off via SQLite checkpointing
- **Streaming ZIP** — the web UI writes ZIP downloads to disk instead of RAM, avoiding memory spikes on large exports
- **Efficient polling** — the web UI only sends new log lines since the client's last poll

### Batching for free-tier quotas

Google CSE free tier = 100 queries/day. Planning guide:

| Assets | Candidates/asset | Queries used |
|---|---|---|
| 33 | 3 | ~99 (full day) |
| 50 | 2 | ~100 |
| 100 | 1 | ~100 |

Use `--resume` to continue across days.

## Project Structure

| File | Purpose |
|---|---|
| `common.py` | Shared utilities — CSV loading, manufacturer cleaning, deduplication |
| `cache.py` | Persistent image cache and run progress (SQLite) |
| `searcher.py` | Search API abstraction (Google CSE + SerpAPI) with connection reuse |
| `image_handler.py` | Image download, validation, and SAP-ready processing |
| `asset_image_finder.py` | CLI entry point |
| `app.py` | Flask web UI |
| `csv_to_xlsx.py` | Excel export with embedded images |
