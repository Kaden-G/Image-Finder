# Asset Image Finder

Finds and downloads SAP-ready product identification images from a CSV asset list.

## Output Spec
- Format: JPEG, quality 85
- Dimensions: 800×600 px, white-padded, aspect ratio preserved
- Color space: sRGB
- Naming: `0042_cisco_catalyst-2960-switch.jpg`

> **SAP note:** 800×600 (4:3) is the default. Verify your SAP instance's image field
> constraints before bulk import — some modules use 1:1 square thumbnails or cap file size.
> Adjust `quality=85` in `image_handler.py` if needed.

## Setup

### 1. Install dependencies
```bash
pip install -r requirements.txt
```

### 2. Get a Google Custom Search API key (free, recommended)
1. Go to https://console.cloud.google.com/apis/credentials → Create API Key
2. Enable the **Custom Search API** at https://console.cloud.google.com/apis/library
3. Go to https://programmablesearchengine.google.com/ → New Search Engine
   - Set "Search the entire web" = ON
   - Copy the Search Engine ID (CSE ID)
4. Free tier: **100 queries/day** (~33 assets at 3 candidates each)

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

Use `--resume` to continue across days. The tool checkpoints after every row.

## Fallback: SerpAPI

If you prefer SerpAPI, uncomment `SERPAPI_KEY` in `.env`. Free tier: 100 searches/month.
The tool auto-detects which API is configured; Google CSE takes priority if both are set.
