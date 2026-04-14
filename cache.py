"""
Persistent image cache and run progress — avoids redundant API calls across
runs and tracks per-run progress in SQLite.

Stores a SQLite index mapping (manufacturer, description) -> cached image,
with the actual image files in cache/images/.
"""

import logging
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_CACHE_DIR = Path(__file__).parent / 'cache'


def _cache_key(manufacturer: str, description: str) -> str:
    return f"{manufacturer.strip().lower()}|||{description.strip().lower()}"


class ImageCache:
    def __init__(self, cache_dir: Path = DEFAULT_CACHE_DIR):
        self.cache_dir = cache_dir
        self.images_dir = cache_dir / 'images'
        self.db_path = cache_dir / 'cache.db'
        self.images_dir.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.execute('PRAGMA journal_mode=WAL')
        self._init_db()

    def _init_db(self):
        self._conn.executescript('''
            CREATE TABLE IF NOT EXISTS image_cache (
                cache_key    TEXT PRIMARY KEY,
                manufacturer TEXT NOT NULL,
                description  TEXT NOT NULL,
                image_file   TEXT NOT NULL,
                image_url    TEXT NOT NULL,
                search_query TEXT NOT NULL,
                created_at   TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS run_progress (
                run_id    TEXT NOT NULL,
                cache_key TEXT NOT NULL,
                PRIMARY KEY (run_id, cache_key)
            );
        ''')

    def lookup(self, manufacturer: str, description: str) -> dict | None:
        key = _cache_key(manufacturer, description)
        self._conn.row_factory = sqlite3.Row
        row = self._conn.execute(
            'SELECT * FROM image_cache WHERE cache_key = ?', (key,)
        ).fetchone()

        if not row:
            return None

        cached_image = self.images_dir / row['image_file']
        if not cached_image.exists():
            logger.warning(f"Cache hit but image missing on disk: {row['image_file']}, removing entry")
            self.remove(manufacturer, description)
            return None

        logger.info(f"Cache hit: {manufacturer} — {description}")
        return {
            'image_file': row['image_file'],
            'image_url': row['image_url'],
            'search_query': row['search_query'],
            'cached_image_path': cached_image,
        }

    def store(self, manufacturer: str, description: str,
              image_path: Path, image_url: str, search_query: str):
        key = _cache_key(manufacturer, description)
        cache_filename = f"{abs(hash(key)):016x}.jpg"
        dest = self.images_dir / cache_filename

        if not dest.exists():
            shutil.copy2(image_path, dest)

        self._conn.execute('''
            INSERT OR REPLACE INTO image_cache
                (cache_key, manufacturer, description, image_file, image_url, search_query, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        ''', (key, manufacturer.strip(), description.strip(),
              cache_filename, image_url, search_query,
              datetime.now().isoformat()))
        self._conn.commit()
        logger.info(f"Cached: {manufacturer} — {description}")

    def remove(self, manufacturer: str, description: str):
        key = _cache_key(manufacturer, description)
        self._conn.execute('DELETE FROM image_cache WHERE cache_key = ?', (key,))
        self._conn.commit()

    def stats(self) -> dict:
        count = self._conn.execute('SELECT COUNT(*) FROM image_cache').fetchone()[0]
        image_files = list(self.images_dir.glob('*.jpg'))
        size_mb = sum(f.stat().st_size for f in image_files) / (1024 * 1024)
        return {'entries': count, 'images_on_disk': len(image_files), 'size_mb': round(size_mb, 1)}

    # ------------------------------------------------------------------
    # Run progress — replaces the JSON progress file
    # ------------------------------------------------------------------

    def load_progress(self, run_id: str) -> set[str]:
        rows = self._conn.execute(
            'SELECT cache_key FROM run_progress WHERE run_id = ?', (run_id,)
        ).fetchall()
        return {r[0] for r in rows}

    def mark_completed(self, run_id: str, cache_key: str):
        self._conn.execute(
            'INSERT OR IGNORE INTO run_progress (run_id, cache_key) VALUES (?, ?)',
            (run_id, cache_key)
        )
        self._conn.commit()

    def clear_progress(self, run_id: str):
        self._conn.execute('DELETE FROM run_progress WHERE run_id = ?', (run_id,))
        self._conn.commit()
