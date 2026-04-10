# Asset Image Finder

Finds and downloads SAP-ready product identification images from a CSV asset list.

Handles large inventories efficiently — deduplicates before searching, batches by
quota, and rotates through multiple API keys automatically.

---

## Output Spec

- **Format:** JPEG, quality 85
- **Dimensions:** 800×600 px, white-padded, aspect ratio preserved
- **Color space:** sRGB
- **Naming:** `0042_cisco-systems_catalyst-9300-48-port-switch.jpg`

> **SAP note:** 800×600 (4:3) is the default. Verify your SAP instance's image field
> constraints before bulk import — some modules use 1:1 square thumbnails or cap file
> size. Adjust `quality=85` in `image_handler.py` if needed.

---

## Setup

### 1. Install dependencies
```bash
pip install -r requirements.txt
```

### 2. Get a SerpAPI key (recommended)

1. Go to https://serpapi.com and sign up — no credit card required
2. Your API key is on the dashboard under **Your Private API Key**
3. Free tier: **250 searches/month**

### 3. Configure your .env
```bash
cp .env.example .env
```

Edit `.env` — for a single key it looks like this:
```
SERPAPI_KEY=your_actual_key_here
```

For multiple keys (recommended for large CSVs — see [Scaling](#scaling-for-large-csvs)):
```
SERPAPI_KEY=first_key_here
SERPAPI_KEY_2=second_key_here
SERPAPI_KEY_3=third_key_here
```

> **Note:** Do not add quotes, spaces around `=`, or `#` before the key.
> The `#` character comments out the line and the key will be ignored.

### 4. Prepare your CSV

Your CSV must have at minimum these two columns (case-insensitive):
- `Short Description`
- `Manufacturer`

All other columns pass through unchanged to `results.csv`. Column names like
`SHORT DESCRIPTION` or `short description` are all accepted.

---

## Usage

```bash
# Basic run
python asset_image_finder.py assets.csv

# See quota status across all configured keys before running
python asset_image_finder.py assets.csv --quota

# Dry run — shows queries and deduplication stats, no API calls
python asset_image_finder.py assets.csv --dry-run

# Limit searches per run (auto-resumes next run)
python asset_image_finder.py assets.csv --daily-limit 50

# Resume after hitting a quota/daily limit
python asset_image_finder.py assets.csv --resume

# Custom output directory
python asset_image_finder.py assets.csv --output ./my-output

# Adjust delay between API calls (default: 1.0s)
python asset_image_finder.py assets.csv --delay 2.0

# Reduce candidates per asset to stretch quota (default: 3)
python asset_image_finder.py assets.csv --max-candidates 1
```

---

## Output Files

| File | Description |
|---|---|
| `output/images/` | Processed SAP-ready `.jpg` files |
| `output/results.csv` | All rows + `image_filename`, `image_url`, `search_query`, `status` |
| `output/not_found.csv` | Rows where no image was found |
| `output/quota.json` | Per-key monthly quota tracking |
| `output/run.log` | Full processing log |
| `output/progress.json` | Resumability checkpoint (cache + completed rows) |

### Status values in results.csv

| Status | Meaning |
|---|---|
| `found` | Image downloaded and saved successfully |
| `not_found` | All search candidates exhausted, no usable image |
| `skipped_blank` | Manufacturer or description was empty |
| `pending` | Search not yet run (hit daily/quota limit — resume to continue) |
| `error` | Search API error on this row |

---

## Generating the Excel report

After a successful run, convert `results.csv` + `images/` into an Excel file
with images embedded in cells:

```bash
python csv_to_xlsx.py
```

Output: `output/assets_with_images.xlsx`

Override paths if needed:
```bash
python csv_to_xlsx.py --csv output/results.csv --images output/images --out final_report.xlsx
```

---

## Scaling for large CSVs

### How deduplication works

The tool scans your entire CSV before making a single API call, identifies unique
`(Manufacturer, Short Description)` combinations, and searches only those. Every
duplicate row reuses the cached result — no wasted searches.

Example: a 10,000-row CSV with heavy repetition (common in enterprise inventories)
might yield only 800 unique assets, reducing 10,000 potential searches to 800.

Run `--dry-run` first to see exactly how many unique searches your CSV requires:
```bash
python asset_image_finder.py assets.csv --dry-run
```

### Quota planning

SerpAPI free tier = **250 searches/month per key**.

| Unique assets | Candidates/asset | Searches needed | Keys needed (free tier) |
|---|---|---|---|
| 250 | 1 | 250 | 1 key / 1 month |
| 500 | 1 | 500 | 2 keys or 2 months |
| 1,000 | 1 | 1,000 | 4 keys or 4 months |
| 5,000 | 1 | 5,000 | 20 keys or 20 months |

> **Tip:** Use `--max-candidates 1` for large runs — one candidate per asset is
> usually sufficient for well-described equipment and cuts searches by 3×.

### Using multiple API keys

Add keys to `.env` as `SERPAPI_KEY`, `SERPAPI_KEY_2`, `SERPAPI_KEY_3`, etc.
The tool tracks each key's monthly usage in `output/quota.json` and rotates
automatically when one is exhausted.

Each key requires a separate SerpAPI account. The free tier allows one account
per person — coordinate with teammates to pool quota.

Check quota across all keys at any time:
```bash
python asset_image_finder.py assets.csv --quota
```

### Running in daily batches

Use `--daily-limit` to cap searches per run, then `--resume` to continue:

```bash
# Day 1 — run 50 searches
python asset_image_finder.py assets.csv --daily-limit 50

# Day 2 — pick up where you left off
python asset_image_finder.py assets.csv --resume --daily-limit 50

# Day 3, 4, 5...
python asset_image_finder.py assets.csv --resume --daily-limit 50
```

Progress is checkpointed after every unique asset searched, so interrupted
runs (Ctrl+C, network drop, etc.) are safe to resume.

---

## Troubleshooting

**`SSL: CERTIFICATE_VERIFY_FAILED`**
Your network uses a corporate SSL proxy (common on enterprise networks).
The tool disables SSL verification by default to handle this. If you still see
errors, check that your proxy isn't blocking serpapi.com entirely.

**`No search API keys have remaining quota this month`**
All configured keys have hit their 250/month limit. Options:
- Wait until the 1st of next month (quota resets automatically)
- Add more keys via `SERPAPI_KEY_2`, `SERPAPI_KEY_3`, etc.
- Upgrade to SerpAPI paid tier ($50/month for 5,000 searches)

**Column not found error**
The tool accepts any casing for `Short Description` and `Manufacturer`.
If you see a missing column error, run `--dry-run` and check the
"Found columns" output — the column may have a leading space or special character.

**Images look wrong or are the wrong product**
Check `output/results.csv` — the `search_query` column shows exactly what was
searched for each row. If the query looks off (e.g. manufacturer name is garbled),
the source data in your CSV may need cleaning before re-running.
