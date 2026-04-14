import io
import re
import requests
import logging
import urllib3
from PIL import Image

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

logger = logging.getLogger(__name__)

_session = requests.Session()
_session.verify = False
_session.headers.update({
    'User-Agent': 'Mozilla/5.0 (compatible; AssetImageFinder/1.0)'
})

MAGIC_BYTES = {
    b'\xff\xd8\xff': 'jpeg',
    b'\x89PNG': 'png',
    b'GIF8': 'gif',
    b'RIFF': 'webp',
}

def is_image(data: bytes) -> bool:
    for magic, _ in MAGIC_BYTES.items():
        if data[:len(magic)] == magic:
            return True
    return False

def download_image(url: str, timeout: int = 10) -> bytes | None:
    try:
        resp = _session.get(url, timeout=timeout)
        if resp.status_code == 404:
            logger.warning(f"Image not found (404): {url}")
            return None
        if resp.status_code == 403:
            logger.warning(f"Image access denied (403): {url}")
            return None
        resp.raise_for_status()
        data = resp.content
        if len(data) < 100:
            logger.warning(f"Response too small ({len(data)} bytes), likely not an image: {url}")
            return None
        if not is_image(data):
            content_type = resp.headers.get('Content-Type', 'unknown')
            logger.warning(f"URL returned non-image content (Content-Type: {content_type}): {url}")
            return None
        return data
    except requests.exceptions.Timeout:
        logger.warning(f"Download timed out after {timeout}s: {url}")
        return None
    except requests.exceptions.ConnectionError as e:
        logger.warning(f"Connection error downloading {url}: {e}")
        return None
    except Exception as e:
        logger.warning(f"Failed to download {url} ({type(e).__name__}): {e}")
        return None

def process_image(raw_bytes: bytes, min_w: int = 400, min_h: int = 300) -> bytes:
    img = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
    if img.width < min_w or img.height < min_h:
        raise ValueError(f"Source image too small: {img.width}x{img.height} (min {min_w}x{min_h})")
    img.thumbnail((800, 600), Image.LANCZOS)
    canvas = Image.new("RGB", (800, 600), (255, 255, 255))
    offset = ((800 - img.width) // 2, (600 - img.height) // 2)
    canvas.paste(img, offset)
    out = io.BytesIO()
    canvas.save(out, format="JPEG", quality=85, optimize=True)
    return out.getvalue()

def sanitize(text: str, max_len: int = 40) -> str:
    text = text.lower().strip()
    text = re.sub(r'[^a-z0-9]+', '-', text)
    text = text.strip('-')
    return text[:max_len]

def make_filename(row_index: int, manufacturer: str, description: str,
                  total_rows: int = 10000) -> str:
    m = sanitize(manufacturer)
    d = sanitize(description)
    width = max(4, len(str(total_rows - 1)))
    return f"{row_index:0{width}d}_{m}_{d}.jpg"