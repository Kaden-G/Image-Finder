import io
import re
import requests
import logging
import urllib3
from PIL import Image

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

logger = logging.getLogger(__name__)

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
        resp = requests.get(url, timeout=timeout, verify=False, headers={
            'User-Agent': 'Mozilla/5.0 (compatible; AssetImageFinder/1.0)'
        })
        resp.raise_for_status()
        data = resp.content
        if not is_image(data):
            logger.warning(f"URL did not return image content: {url}")
            return None
        return data
    except Exception as e:
        logger.warning(f"Failed to download {url}: {e}")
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

def make_filename(row_index: int, manufacturer: str, description: str) -> str:
    m = sanitize(manufacturer)
    d = sanitize(description)
    return f"{row_index:04d}_{m}_{d}.jpg"