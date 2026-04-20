import os
import time
import logging
import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

logger = logging.getLogger(__name__)

_session = requests.Session()
_session.verify = False

REJECT_KEYWORDS = ['logo', 'icon', 'clip art', 'clipart', 'vector', 'diagram',
                   'schematic', 'drawing', 'illustration', 'blueprint', 'chart']

def _valid_key(val):
    return bool(val and 'your_' not in val.lower())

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
        resp = _session.get(url, params=params, timeout=30)
        if resp.status_code == 403:
            error_detail = resp.json().get('error', {}).get('message', resp.text[:200])
            logger.error(f"Google CSE auth/quota error (403): {error_detail}")
            raise EnvironmentError(f"Google CSE API returned 403: {error_detail}")
        if resp.status_code == 429:
            logger.error("Google CSE rate limit exceeded (429). Wait or reduce --max-candidates.")
            raise EnvironmentError("Google CSE daily quota exceeded.")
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
    except EnvironmentError:
        raise
    except requests.exceptions.Timeout:
        logger.warning(f"Google CSE request timed out for query: {query}")
        return []
    except requests.exceptions.ConnectionError as e:
        logger.warning(f"Google CSE connection error: {e}")
        return []
    except Exception as e:
        logger.warning(f"Google CSE search failed ({type(e).__name__}): {e}")
        return []

def search_serpapi(query: str, api_key: str, max_results: int = 3,
                   retries: int = 3, backoff: float = 2.0) -> list[dict]:
    url = "https://serpapi.com/search"
    params = {
        'api_key': api_key,
        'engine': 'google_images',
        'q': query,
        'num': max_results,
    }
    for attempt in range(1, retries + 1):
        try:
            resp = _session.get(url, params=params, timeout=30)
            if resp.status_code == 401:
                logger.error("SerpAPI key is invalid (401). Check your SERPAPI_KEY.")
                raise EnvironmentError("SerpAPI returned 401: invalid API key.")
            if resp.status_code == 429:
                logger.error("SerpAPI rate limit exceeded (429). You may have hit your monthly quota.")
                raise EnvironmentError("SerpAPI monthly quota exceeded.")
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
        except EnvironmentError:
            raise  # don't retry auth/quota errors
        except requests.exceptions.Timeout:
            logger.warning(f"SerpAPI timeout on attempt {attempt}/{retries} for query: {query}")
            if attempt < retries:
                time.sleep(backoff * attempt)  # 2s, 4s, 6s
            else:
                logger.error(f"SerpAPI gave up after {retries} attempts: {query}")
                return []
        except requests.exceptions.ConnectionError as e:
            logger.warning(f"SerpAPI connection error on attempt {attempt}/{retries}: {e}")
            if attempt < retries:
                time.sleep(backoff * attempt)
            else:
                return []
        except Exception as e:
            logger.warning(f"SerpAPI search failed ({type(e).__name__}): {e}")
            return []

def find_image_candidates(manufacturer: str, description: str,
                          max_candidates: int = 3,
                          delay: float = 1.0,
                          google_key: str | None = None,
                          google_cse: str | None = None,
                          serp_key: str | None = None,
                          prefer: str | None = None) -> tuple[list[dict], str]:
    """
    Returns (candidates, query_used).
    Tries each query strategy in order until candidates are found.

    Credentials default to env vars when not passed — callers that receive
    user-supplied keys (e.g. the web UI) should pass them explicitly instead
    of mutating os.environ, which would leak across concurrent jobs.

    `prefer` ('google' or 'serp') forces a provider when both are configured;
    without it we fall back to Google > SerpAPI priority for CLI compatibility.
    """
    google_key = google_key or os.getenv('GOOGLE_API_KEY')
    google_cse = google_cse or os.getenv('GOOGLE_CSE_ID')
    serp_key = serp_key or os.getenv('SERPAPI_KEY')

    has_google = _valid_key(google_key) and _valid_key(google_cse)
    has_serp = _valid_key(serp_key)

    # Resolve provider: explicit `prefer` wins if that provider's keys exist,
    # otherwise fall back to Google-first priority.
    if prefer == 'serp' and has_serp:
        use_google = False
    elif prefer == 'google' and has_google:
        use_google = True
    elif has_google:
        use_google = True
    elif has_serp:
        use_google = False
    else:
        raise EnvironmentError(
            "No search API configured. Set GOOGLE_API_KEY + GOOGLE_CSE_ID "
            "or SERPAPI_KEY in your .env file."
        )

    queries = _build_queries(manufacturer, description)

    for i, query in enumerate(queries):
        logger.info(f"Searching: {query}")
        if use_google:
            results = search_google_cse(query, google_key, google_cse, max_candidates * 2)
        else:
            results = search_serpapi(query, serp_key, max_candidates * 2)

        # Filter obvious rejects and minimum size
        filtered = [
            r for r in results
            if not _should_reject(r['url'], r['title'])
            and r.get('width', 0) >= 400
            and r.get('height', 0) >= 300
        ]

        if filtered:
            return filtered[:max_candidates], query

        # Rate-limit between queries, but not after the last one
        if i < len(queries) - 1:
            time.sleep(delay)

    # Last resort: return unfiltered from final query
    return results[:max_candidates] if results else [], queries[-1]