"""Manual price-only report, independent of review availability and paid services."""

import argparse
import json
from datetime import UTC, datetime
from html import escape
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlsplit

from competitive_intelligence.config import ProductConfig, load_product_catalog
from competitive_intelligence.contracts import Vendor
from competitive_intelligence.fetching import (
    DirectHttpFetcher,
    FetchError,
    FetchRequest,
    FetchResult,
    FetchTimeoutError,
    PageFetcher,
)
from competitive_intelligence.live import LIVE_CONFIG, check_identity, pages
from competitive_intelligence.parsing import (
    ObservationStockStatus,
    ParserRegistry,
    ProductObservation,
    UnsupportedRetailerError,
)


def fetch_listing(fetcher: PageFetcher, url: str) -> FetchResult:
    request = FetchRequest(url=url, timeout_seconds=20, max_response_bytes=8_000_000)
    try:
        return fetcher.fetch(request)
    except FetchTimeoutError:
        try:
            return fetcher.fetch(request)
        except FetchTimeoutError as exc:
            raise FetchTimeoutError("page fetch timed out twice (20s socket timeout)") from exc


class MissingEvidence(ValueError):
    """The returned product page has insufficient static evidence."""


def read_listing(
    client: PageFetcher, product: ProductConfig, vendor: Vendor, url: str, *, rendered: bool = False
) -> ProductObservation:
    result = (
        client.fetch(FetchRequest(url=url, timeout_seconds=20, max_response_bytes=8_000_000))
        if rendered
        else fetch_listing(client, url)
    )
    if result.status_code != 200:
        raise FetchError(f"HTTP status {result.status_code}")
    if urlsplit(result.final_url).scheme != "https":
        raise FetchError("unexpected redirect")
    page = result.html.lower()
    if any(
        marker in page
        for marker in (
            "enter the characters you see below",
            "verify you are human",
            "robot or human?",
            "press and hold to confirm",
        )
    ):
        raise FetchError("possible human verification page")
    item = (
        ParserRegistry()
        .get(vendor)
        .parse(result, product_id=product.product_id, observed_at=datetime.now(UTC))
    )
    if not item.product_name:
        raise MissingEvidence(
            "missing: product_name, final_price, stock_status"
            if item.final_price is None and item.stock_status == ObservationStockStatus.UNKNOWN
            else "missing: product_name"
        )
    check_identity(product, item)
    # Never link a report to a session-specific redirect.
    item.source_url = url
    if not item.final_price and item.stock_status == ObservationStockStatus.UNKNOWN:
        raise MissingEvidence("missing: final_price, stock_status")
    return item


def price_report(
    fetcher: PageFetcher, config: Path = LIVE_CONFIG, browser: PageFetcher | None = None
) -> dict[str, object]:
    catalog = load_product_catalog(config)
    pages(catalog, Path("."))
    now = datetime.now(UTC)
    rows: list[ProductObservation] = []
    failures = []
    diagnostics = []
    inventory = []
    counts = {}
    for product in catalog.products:
        if not product.enabled:
            continue
        counts[product.product_id] = 0
        for vendor, url in product.urls.model_dump(mode="json").items():
            log: dict[str, object] = {
                "product_id": product.product_id,
                "vendor": vendor,
                "source_url": url,
                "method": "direct_http",
            }
            diagnostics.append(log)
            try:
                try:
                    item = read_listing(fetcher, product, Vendor(vendor), url)
                except MissingEvidence as missing:
                    if browser is None:
                        raise
                    log.update(method="browser", direct_reason=str(missing))
                    item = read_listing(browser, product, Vendor(vendor), url, rendered=True)
                log.update(
                    stock_status=item.stock_status.value, extraction=item.extraction_method.value
                )
                if not item.final_price:
                    inventory.append(item.model_dump(mode="json"))
                    log.update(status="stock_only", reason="missing or invalid price")
                else:
                    rows.append(item)
                    counts[product.product_id] += 1
                    log.update(
                        status="price_only"
                        if item.stock_status == ObservationStockStatus.UNKNOWN
                        else "verified"
                    )
                    continue
            except (FetchError, MissingEvidence) as exc:
                log.update(status="unavailable", reason=str(exc))
            except UnsupportedRetailerError:
                log.update(status="unavailable", reason="unexpected retailer or redirect")
            except (OSError, HTTPException):
                log.update(status="unavailable", reason="transport interrupted")
            except ValueError:
                log.update(status="unavailable", reason="invalid listing or model/color mismatch")
            failures.append(f"{product.product_id} / {vendor}: {log['reason']}")
    if not rows:
        raise ValueError("No verified prices. " + " | ".join(failures))
    comparison = all(count >= 2 for count in counts.values())
    status = "comparison" if comparison else "partial"
    heading = (
        "Live price comparison"
        if comparison
        else "Partial price report — insufficient offers for comparison"
    )
    rows.sort(key=lambda r: (r.product_id, r.final_price or 0))
    body = [
        '<div style="font-family:Arial;color:#18344a;max-width:650px;margin:auto">',
        f"<h2>{heading}</h2>",
        f"<p>{now:%Y-%m-%d %H:%M UTC} · Currency unverified · Check source before comparing</p>",
    ]
    for row in rows:
        stock = row.stock_status.value.replace("_", " ")
        body.append(
            f'<p style="background:#eef;padding:8px"><b>{escape(row.product_name or "")}</b><br>'
            f'<a href="{escape(row.source_url)}">{row.vendor.value}</a> · '
            f"<strong>{row.final_price}</strong> · {stock}</p>"
        )
    for stock_item in inventory:
        body.append(
            f"<p>{escape(stock_item['product_id'])} / {stock_item['vendor']}: "
            f"{stock_item['stock_status']} (no verified price)</p>"
        )
    if failures:
        body.append(
            "<h3>Unavailable listings</h3>" + "".join(f"<p>{escape(f)}</p>" for f in failures)
        )
    body.append("<p>Check seller, variant and shipping before purchase.</p></div>")
    noun = "listing" if len(rows) == 1 else "listings"
    return {
        "mode": "live-prices",
        "captured_at": now.isoformat(),
        "status": status,
        "diagnostics": diagnostics,
        "stock_only": inventory,
        "price_counts": counts,
        "unavailable": failures,
        "prices": [r.model_dump(mode="json") for r in rows],
        "email_content": {
            "subject": f"[Live {status}] {len(rows)} {noun} · {len(failures)} unavailable",
            "html": "".join(body),
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--browser", action="store_true")
    adapter: PageFetcher | None = None
    if parser.parse_args().browser:
        from competitive_intelligence.browser import PlaywrightFetcher

        adapter = PlaywrightFetcher()
    print(json.dumps(price_report(DirectHttpFetcher(), browser=adapter)))
