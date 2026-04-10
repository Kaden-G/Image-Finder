import os
import time
import json
import logging
import requests
import urllib3
from pathlib import Path
from datetime import date

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

logger = logging.getLogger(__name__)

REJECT_KEYWORDS = ['logo', 'icon', 'clip art', 'clipart', 'vector', 'diagram',
                   'schematic', 'drawing', 'illustration', 'blueprint', 'chart']

# ---------------------------------------------------------------------------
# Multi-key quota tracking
# Keys are read from .env as SERPAPI_KEY, SERPAPI_KEY_2, SERPAPI_KEY_3, ...
# Quota state is persisted in output/quota.json
# ---------------------------------------------------------------------------

QUOTA_PER_KEY = 250  # free tier monthly limit per key

def load_quota(quota_file: Path) -> dict:
    if quota_file.exists():
        with open(quota_file) as f:
            return json.load(f)
    return {}

def save_quota(quota_file: Path, quota: dict):
    quota_file.parent.mkdir(parents=True, exist_ok=True)
    with open(quota_file, 'w') as f:
        json.dump(quota, f, indent=2)

def get_available_key(quota_file: Path) -> str | None:
    """
    Return the first API key that has quota remaining this month.
    Keys are read from env: SERPAPI_KEY, SERPAPI_KEY_2, SERPAPI_KEY_3, ...
    """
    keys = []
    base = os.getenv('SERPAPI_KEY')
    if base:
        keys.append(base)
    i = 2
    while True:
        k = os.getenv(f'SERPAPI_KEY_{i}')
        if not k:
            break
        keys.append(k)
        i += 1

    if not keys:
        return None

    quota = load_quota(quota_file)
    month = date.today().strftime('%Y-%m')

    for key in keys:
        used = quota.get(key, {}).get(month, 0)
        if used < QUOTA_PER_KEY:
            return key

    return None  # all keys exhausted

def record_search(quota_file: Path, key: str, count: int = 1):
    quota = load_quota(quota_file)
    month = date.today().strftime('%Y-%m')
    if key not in quota:
        quota[key] = {}
    quota[key][month] = quota[key].get(month, 0) + count
    save_quota(quota_file, quota)

def quota_summary(quota_file: Path) -> str:
    """Return a human-readable quota summary for all keys."""
    keys = []
    base = os.getenv('SERPAPI_KEY')
    if base:
        keys.append(base)
    i = 2
    while True:
        k = os.getenv(f'SERPAPI_KEY_{i}')
        if not k:
            break
        keys.append(k)
        i += 1

    if not keys:
        return "No API keys configured."

    quota = load_quota(quota_file)
    month = date.today().strftime('%Y-%m')
    lines = [f"Quota summary ({month}):"]
    total_remaining = 0
    for idx, key in enumerate(keys, 1):
        used = quota.get(key, {}).get(month, 0)
        remaining = QUOTA_PER_KEY - used
        total_remaining += remaining
        label = f"Key {idx} (...{key[-6:]})"
        lines.append(f"  {label}: {used}/{QUOTA_PER_KEY} used, {remaining} remaining")
    lines.append(f"  Total remaining this month: {total_remaining}")
    return '\n'.join(lines)

# ---------------------------------------------------------------------------
# Search functions
# ---------------------------------------------------------------------------

def _should_reject(url: str, title: str) -> bool:
    combined = (url + ' ' + title).lower()
    return any(kw in combined for kw in REJECT_KEYWORDS)

def _build_queries(manufacturer: str, description: str) -> list[str]:
    m, d = manufacturer.strip(), description.strip()
    return [
        f'"{m} {d}" product photo white background',
        f'"{m} {d}" equipment',
        f'{d} {m}',
    ]

def search_google_cse(query: str, api_key: str, cse_id: str,
                      max_results: int = 3) -> list[dict]:
    url = "https://www.googleapis.com/customsearch/v1"
    params = {
        'key': api_key,
        'cx': cse_id,
        'q': query,
        'searchType': 'image',
        'num': max_results,
        'imgSize': 'medium',
        'imgType': 'photo',
    }
    try:
        resp = requests.get(url, params=params, timeout=10, verify=False)
        resp.raise_for_status()
        items = resp.json().get('items', [])
        results = []
        for item in items:
            image_info = item.get('image', {})
            results.append({
                'url': item.get('link', ''),
                'title': item.get('title', ''),
                'width': image_info.get('width', 0),
                'height': image_info.get('height', 0),
            })
        return results
    except Exception as e:
        logger.warning(f"Google CSE search failed: {e}")
        return []

def search_serpapi(query: str, api_key: str, max_results: int = 3) -> list[dict]:
    url = "https://serpapi.com/search"
    params = {
        'api_key': api_key,
        'engine': 'google_images',
        'q': query,
        'num': max_results,
    }
    try:
        resp = requests.get(url, params=params, timeout=10, verify=False)
        resp.raise_for_status()
        items = resp.json().get('images_results', [])[:max_results]
        results = []
        for item in items:
            results.append({
                'url': item.get('original', ''),
                'title': item.get('title', ''),
                'width': item.get('original_width', 0),
                'height': item.get('original_height', 0),
            })
        return results
    except Exception as e:
        logger.warning(f"SerpAPI search failed: {e}")
        return []

def find_image_candidates(manufacturer: str, description: str,
                          max_candidates: int = 3,
                          delay: float = 1.0,
                          quota_file: Path = Path('output/quota.json')) -> tuple[list[dict], str]:
    """
    Returns (candidates, query_used).
    Tries each query strategy in order until candidates are found.
    Automatically rotates through available API keys respecting monthly quota.
    """
    google_key = os.getenv('GOOGLE_API_KEY')
    google_cse = os.getenv('GOOGLE_CSE_ID')
    serp_key = get_available_key(quota_file)

    if not (google_key and google_cse) and not serp_key:
        raise EnvironmentError(
            "No search API keys have remaining quota this month.\n"
            "Add more keys to .env as SERPAPI_KEY_2, SERPAPI_KEY_3, etc.\n"
            f"{quota_summary(quota_file)}"
        )

    queries = _build_queries(manufacturer, description)
    results = []

    for query in queries:
        logger.info(f"Searching: {query}")
        if google_key and google_cse:
            results = search_google_cse(query, google_key, google_cse, max_candidates * 2)
        else:
            results = search_serpapi(query, serp_key, max_candidates * 2)
            record_search(quota_file, serp_key)

        time.sleep(delay)

        filtered = [
            r for r in results
            if not _should_reject(r['url'], r['title'])
            and r.get('width', 0) >= 400
            and r.get('height', 0) >= 300
        ]

        if filtered:
            return filtered[:max_candidates], query

    return results[:max_candidates] if results else [], queries[-1]
