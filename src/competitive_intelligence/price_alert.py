"""Manual price-only report, independent of review availability and paid services."""

import json
from datetime import UTC, datetime
from html import escape
from pathlib import Path

from competitive_intelligence.config import load_product_catalog
from competitive_intelligence.contracts import Vendor
from competitive_intelligence.fetching import (
    DirectHttpFetcher,
    FetchError,
    FetchRequest,
    FetchResult,
    FetchTimeoutError,
    PageFetcher,
)
from competitive_intelligence.live import LIVE_CONFIG, check_listing, pages
from competitive_intelligence.parsing import (
    ObservationConversionError,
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


class ListingError(ValueError):
    """Only fixed diagnostics may be displayed in workflow errors."""


def price_report(fetcher: PageFetcher, config: Path = LIVE_CONFIG) -> dict[str, object]:
    catalog = load_product_catalog(config)
    pages(catalog, Path("."))
    registry = ParserRegistry()
    now = datetime.now(UTC)
    rows: list[ProductObservation] = []
    failures = []
    for product in catalog.products:
        if not product.enabled:
            continue
        for vendor, url in product.urls.model_dump(mode="json").items():
            try:
                result = fetch_listing(fetcher, url)
                if result.status_code != 200:
                    raise ListingError(f"HTTP status {result.status_code}")
                item = registry.get(Vendor(vendor)).parse(
                    result, product_id=product.product_id, observed_at=now
                )
                try:
                    check_listing(product, item)
                except ObservationConversionError as exc:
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
                        raise ListingError("possible human verification page") from exc
                    raise ListingError(str(exc)) from exc
                except ValueError as exc:
                    if not item.final_price:
                        raise ListingError("invalid price") from exc
                    raise ListingError("model or color mismatch") from exc
                rows.append(item)
            except (FetchError, ValueError) as exc:
                if isinstance(exc, (FetchError, ListingError)):
                    reason = str(exc)
                elif isinstance(exc, UnsupportedRetailerError):
                    reason = "unexpected retailer or redirect"
                else:
                    reason = "invalid listing data"
                failures.append(f"{product.product_id} / {vendor}: {reason}")
    if not rows or any(
        sum(r.product_id == p.product_id for r in rows) < 2 for p in catalog.products if p.enabled
    ):
        raise ValueError("Need at least two verified retailers. " + " | ".join(failures))
    rows.sort(key=lambda r: (r.product_id, r.final_price or 0))
    body = [
        '<div style="font-family:Arial;color:#18344a;max-width:650px;margin:auto">',
        "<h2>Live price comparison</h2>",
        f"<p>{now:%Y-%m-%d %H:%M UTC} · USD · Price and stock only</p>",
    ]
    for row in rows:
        stock = row.stock_status.value.replace("_", " ")
        body.append(
            f'<p style="background:#eef;padding:8px"><b>{escape(row.product_name or "")}</b><br>'
            f'<a href="{escape(row.source_url)}">{row.vendor.value}</a> · '
            f"<strong>USD {row.final_price}</strong> · {stock}</p>"
        )
    if failures:
        body.append(
            "<h3>Unavailable listings</h3>" + "".join(f"<p>{escape(f)}</p>" for f in failures)
        )
    body.append("<p>Check seller, variant and shipping before purchase.</p></div>")
    return {
        "mode": "live-prices",
        "captured_at": now.isoformat(),
        "unavailable": failures,
        "prices": [r.model_dump(mode="json") for r in rows],
        "email_content": {
            "subject": f"[Live prices] {len(rows)} listings · {len(failures)} unavailable",
            "html": "".join(body),
        },
    }


if __name__ == "__main__":
    print(json.dumps(price_report(DirectHttpFetcher())))
