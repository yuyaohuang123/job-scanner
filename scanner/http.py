"""A polite HTTP session: paced per provider, and patient with 429s.

Most of the firms we scan share a handful of providers -- around sixty sit
on *.myworkdayjobs.com alone. A per-firm delay does nothing about that,
because the next firm is a different host but the same servers, so a run
that walks the config quickly looks like one client hammering Workday. It
duly started answering 429 Too Many Requests, which failed a whole morning's
scan.

So pacing is grouped by provider rather than by hostname, and a 429 or 503
is retried with backoff (honouring Retry-After when it is sent) instead of
being treated as a dead firm.
"""

import random
import threading
import time

import requests

# Hostname suffixes that represent one provider behind many tenant subdomains.
PROVIDERS = [
    "myworkdayjobs.com",
    "greenhouse.io",
    "lever.co",
    "smartrecruiters.com",
    "ashbyhq.com",
    "workable.com",
    "oraclecloud.com",
    "successfactors.com",
    "avature.net",
    "eightfold.ai",
]

DEFAULT_MIN_INTERVAL = 1.2   # seconds between calls to the same provider
MAX_RETRIES = 4
BACKOFF_BASE = 4.0           # seconds; doubles each retry
MAX_BACKOFF = 90.0
RETRY_STATUSES = {429, 500, 502, 503, 504}


def provider_of(url):
    """Group tenant hosts under the provider that actually serves them."""
    host = url.split("//", 1)[-1].split("/", 1)[0].lower()
    for suffix in PROVIDERS:
        if host == suffix or host.endswith("." + suffix):
            return suffix
    return host  # a firm on its own infrastructure is its own group


class PoliteSession(requests.Session):
    """Session that paces requests per provider and retries rate limits."""

    def __init__(self, min_interval=DEFAULT_MIN_INTERVAL, max_retries=MAX_RETRIES):
        super().__init__()
        self.min_interval = min_interval
        self.max_retries = max_retries
        self._last_call = {}
        self._lock = threading.Lock()
        self.throttle_waits = 0.0   # total seconds spent waiting, for the log
        self.retries_made = 0

    def _wait_turn(self, provider):
        with self._lock:
            last = self._last_call.get(provider, 0.0)
            # A little jitter so parallel runs don't synchronise into bursts.
            gap = self.min_interval + random.uniform(0, 0.3)
            wait = last + gap - time.monotonic()
            if wait > 0:
                self.throttle_waits += wait
                time.sleep(wait)
            self._last_call[provider] = time.monotonic()

    def request(self, method, url, **kwargs):
        provider = provider_of(url)
        last_error = None
        for attempt in range(self.max_retries + 1):
            self._wait_turn(provider)
            try:
                response = super().request(method, url, **kwargs)
            except requests.RequestException as exc:
                last_error = exc
                if attempt >= self.max_retries:
                    raise
                time.sleep(min(BACKOFF_BASE * (2 ** attempt), MAX_BACKOFF))
                self.retries_made += 1
                continue

            if response.status_code not in RETRY_STATUSES or attempt >= self.max_retries:
                return response

            # Prefer the server's own guidance when it sends Retry-After.
            delay = min(BACKOFF_BASE * (2 ** attempt), MAX_BACKOFF)
            header = response.headers.get("Retry-After")
            if header:
                try:
                    delay = max(delay, min(float(header), MAX_BACKOFF))
                except ValueError:
                    pass
            self.retries_made += 1
            time.sleep(delay)

        if last_error:
            raise last_error
        return response
