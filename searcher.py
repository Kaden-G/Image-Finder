import os
import time
import logging
import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

logger = logging.getLogger(__name__)

REJECT_KEYWORDS = ['logo', 'icon', 'clip art', 'clipart', 'vector', 'diagram',
                   'schematic', 'drawing', 'illustration', 'blueprint', 'chart']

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
                          delay: float = 1.0) -> tuple[list[dict], str]:
    """
    Returns (candidates, query_used).
    Tries each query strategy in order until candidates are found.
    """
    google_key = os.getenv('GOOGLE_API_KEY')
    google_cse = os.getenv('GOOGLE_CSE_ID')
    serp_key = os.getenv('SERPAPI_KEY')

    if not (google_key and google_cse) and not serp_key:
        raise EnvironmentError(
            "No search API configured. Set GOOGLE_API_KEY + GOOGLE_CSE_ID "
            "or SERPAPI_KEY in your .env file."
        )

    queries = _build_queries(manufacturer, description)

    for query in queries:
        logger.info(f"Searching: {query}")
        if google_key and google_cse:
            results = search_google_cse(query, google_key, google_cse, max_candidates * 2)
        else:
            results = search_serpapi(query, serp_key, max_candidates * 2)

        time.sleep(delay)

        # Filter obvious rejects and minimum size
        filtered = [
            r for r in results
            if not _should_reject(r['url'], r['title'])
            and r.get('width', 0) >= 400
            and r.get('height', 0) >= 300
        ]

        if filtered:
            return filtered[:max_candidates], query

    # Last resort: return unfiltered from final query
    return results[:max_candidates] if results else [], queries[-1]