"""Common interface every ingestion source implements: fetch() -> validate() -> store().

`run()` wires the three together and is the only entry point the scheduler calls -- it catches
everything so one source having a bad day (auth error, malformed response, network blip) never
takes down the scheduler loop or the other sources' runs in the same tick.
"""
import hashlib
import json
import os
import time
from abc import ABC, abstractmethod
from urllib.parse import urlparse

import requests
from sqlalchemy.orm import Session
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from db.models import RawSnapshot
from logging_setup import get_logger

logger = get_logger(__name__)

CACHE_DIR = os.environ.get("INGESTION_CACHE_DIR", "/tmp/ingestion_cache")
DEFAULT_USER_AGENT = "sports-analytics-bot/0.1 (+contact via Discord)"


class RateLimitedSession:
    """requests.Session wrapper: enforces a minimum gap between requests to the same host,
    retries connection/timeout errors with exponential backoff + jitter, and respects a 429's
    Retry-After header instead of hammering straight back in."""

    def __init__(self, min_interval_seconds: float = 1.0, user_agent: str = DEFAULT_USER_AGENT):
        self.session = requests.Session()
        self.session.headers["User-Agent"] = user_agent
        self.min_interval = min_interval_seconds
        self._last_request_at: dict[str, float] = {}

    def _throttle(self, host: str) -> None:
        last = self._last_request_at.get(host, 0.0)
        wait = self.min_interval - (time.time() - last)
        if wait > 0:
            time.sleep(wait)

    @retry(
        reraise=True,
        stop=stop_after_attempt(4),
        wait=wait_exponential_jitter(initial=1, max=30),
        retry=retry_if_exception_type((requests.ConnectionError, requests.Timeout)),
    )
    def get(self, url: str, **kwargs) -> requests.Response:
        host = urlparse(url).netloc
        self._throttle(host)
        timeout = kwargs.pop("timeout", 15)
        resp = self.session.get(url, timeout=timeout, **kwargs)
        self._last_request_at[host] = time.time()
        if resp.status_code == 429:
            retry_after = float(resp.headers.get("Retry-After", 5))
            logger.info("rate limited, sleeping", extra={"fields": {"host": host, "retry_after": retry_after}})
            time.sleep(retry_after)
            resp = self.session.get(url, timeout=timeout, **kwargs)
            self._last_request_at[host] = time.time()
        return resp


def _cache_key(url: str, params: dict | None) -> str:
    raw = url + json.dumps(params or {}, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


def cached_get_json(session: RateLimitedSession, url: str, params: dict | None = None,
                     headers: dict | None = None, ttl_seconds: int = 300) -> dict:
    """GET with an on-disk cache keyed by url+params. Re-running ingestion within `ttl_seconds`
    (dev iteration, a scheduler double-fire, a retry after a crash) replays the cached response
    instead of spending another request against a rate-limited source."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    path = os.path.join(CACHE_DIR, f"{_cache_key(url, params)}.json")
    if os.path.exists(path) and time.time() - os.path.getmtime(path) < ttl_seconds:
        with open(path) as f:
            return json.load(f)

    resp = session.get(url, params=params, headers=headers)
    if resp.status_code == 200:
        try:
            data = resp.json()
        except ValueError:
            data = {"_raw_text": resp.text}
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f)
        os.replace(tmp, path)
        return data
    return {"_error": True, "status_code": resp.status_code, "_raw_text": resp.text[:500]}


class IngestionSource(ABC):
    name: str
    sport: str

    @abstractmethod
    def fetch(self, **kwargs):
        """Hit the external API/site. Return the raw response (JSON-decoded, or a dict built
        from a scraped page). Only raise for a real failure -- an expected "nothing new" result
        is a normal return value, handled by validate(), not an exception."""

    @abstractmethod
    def validate(self, raw) -> bool:
        """True if `raw` looks usable. False (not an exception) means "nothing to store"."""

    @abstractmethod
    def store(self, db: Session, raw, **kwargs) -> int:
        """Persist the raw snapshot plus any cleaned tables. Return the row count written."""

    def save_raw_snapshot(self, db: Session, endpoint: str, params: dict | None, payload) -> None:
        db.add(RawSnapshot(source=self.name, sport=self.sport, endpoint=endpoint, params=params, payload=payload))

    def run(self, db: Session, **kwargs) -> int:
        try:
            raw = self.fetch(**kwargs)
        except Exception:
            logger.exception("fetch failed", extra={"fields": {"source": self.name, "kwargs": kwargs}})
            return 0

        try:
            ok = self.validate(raw)
        except Exception:
            logger.exception("validate raised", extra={"fields": {"source": self.name}})
            return 0
        if not ok:
            logger.info("nothing to store", extra={"fields": {"source": self.name}})
            return 0

        try:
            n = self.store(db, raw, **kwargs)
            db.commit()
            logger.info("stored", extra={"fields": {"source": self.name, "rows": n}})
            return n
        except Exception:
            db.rollback()
            logger.exception("store failed", extra={"fields": {"source": self.name}})
            return 0
