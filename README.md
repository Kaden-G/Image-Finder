# Asset Image Finder

Finds and downloads SAP-ready product identification images from a CSV asset list. Available as a CLI tool or a web UI.

## Output Spec
- Format: JPEG, quality 85
- Dimensions: 800x600 px, white-padded, aspect ratio preserved
- Color space: sRGB
- Naming: `0042_cisco_catalyst-2960-switch.jpg`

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
```

### Web UI

```bash
python app.py
# Open http://localhost:5000 in your browser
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
| `output/progress.json` | Resumability checkpoint |

## Batching for large CSVs

Google CSE free tier = 100 queries/day. Planning guide:

| Assets | Candidates/asset | Queries used |
|---|---|---|
| 33 | 3 | ~99 (full day) |
| 50 | 2 | ~100 |
| 100 | 1 | ~100 |

Use `--resume` to continue across days. The tool checkpoints after every row and produces a complete `results.csv` on each run, including previously completed rows.

## Project Structure

| File | Purpose |
|---|---|
| `common.py` | Shared utilities — CSV loading, manufacturer cleaning, deduplication |
| `searcher.py` | Search API abstraction (Google CSE + SerpAPI) |
| `image_handler.py` | Image download, validation, and SAP-ready processing |
| `asset_image_finder.py` | CLI entry point |
| `app.py` | Flask web UI |
| `csv_to_xlsx.py` | Excel export with embedded images |
