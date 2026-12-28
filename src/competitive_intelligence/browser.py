"""Optional renderer for product pages missing static evidence."""

import contextlib
import os
from importlib import import_module
from urllib.parse import urlsplit

from competitive_intelligence.fetching import FetchError, FetchMethod, FetchRequest, FetchResult


class PlaywrightFetcher:
    def fetch(self, request: FetchRequest) -> FetchResult:
        try:
            api = import_module("playwright.sync_api")
        except ImportError as exc:
            raise FetchError("Install the browser extra and Chromium") from exc
        try:
            with api.sync_playwright() as engine:
                browser = engine.chromium.launch(executable_path=os.getenv("LIVE_CHROMIUM_PATH"))
                try:
                    page = browser.new_page(accept_downloads=False, service_workers="block")
                    page.set_default_timeout(request.timeout_seconds * 1000)
                    response = page.goto(request.url, wait_until="load")
                    if (
                        response is None
                        or response.status != 200
                        or urlsplit(page.url).hostname != urlsplit(request.url).hostname
                    ):
                        raise FetchError("unexpected browser response")
                    with contextlib.suppress(api.TimeoutError):
                        page.wait_for_selector(
                            '[itemprop="price"], .a-price, .priceView-customer-price, '
                            '[data-testid="price-wrap"]',
                            state="attached",
                            timeout=3000,
                        )
                    html = page.content()
                    if len(html.encode()) > request.max_response_bytes:
                        raise FetchError("rendered page too large")
                    return FetchResult(request.url, page.url, 200, html, FetchMethod.BROWSER)
                finally:
                    browser.close()
        except api.Error as exc:
            raise FetchError("browser unavailable or navigation failed") from exc
