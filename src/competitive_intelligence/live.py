"""Manual live collection. Keep sanitized evidence local to this execution."""

import re
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from competitive_intelligence.capture import sanitize_html
from competitive_intelligence.config import ProductCatalog, ProductConfig
from competitive_intelligence.contracts import Vendor
from competitive_intelligence.fetching import (
    DirectHttpFetcher,
    FetchRequest,
    LocalFixtureFetcher,
    PageFetcher,
)
from competitive_intelligence.parsing import ParserRegistry, ProductObservation
from competitive_intelligence.reviews import AmazonReviewCollector

LIVE_CONFIG = Path("config/products.live.json")


def pages(catalog: ProductCatalog, root: Path) -> dict[str, Path]:
    files = {}
    for product in catalog.products:
        if not product.enabled:
            continue
        for vendor, url in product.urls.model_dump(mode="json").items():
            parts = urlsplit(url)
            if (
                parts.scheme != "https"
                or parts.username
                or parts.port
                or not parts.path.startswith(("/dp/", "/ip/", "/product/", "/site/"))
                or "search" in parts.path
            ):
                raise ValueError(f"Expected a direct HTTPS listing for {vendor}")
            files[url] = root / f"{product.product_id}--{vendor}.html"
    if not files:
        raise ValueError("Enable at least one live product")
    return files


def collect_pages(catalog: ProductCatalog, root: Path, fetcher: PageFetcher | None = None) -> None:
    files = pages(catalog, root)
    client = fetcher or DirectHttpFetcher()
    root.mkdir(parents=True, exist_ok=True)
    for url, path in files.items():
        result = client.fetch(FetchRequest(url=url, max_response_bytes=8_000_000))
        if (
            result.status_code != 200
            or urlsplit(result.final_url).hostname != urlsplit(url).hostname
        ):
            raise ValueError(f"Unexpected response for {path.stem}")
        path.write_text(sanitize_html(result.html), encoding="utf-8")


def live_reviews(catalog: ProductCatalog, root: Path) -> AmazonReviewCollector:
    return AmazonReviewCollector(LocalFixtureFetcher(pages(catalog, root)))


def check_listing(product: ProductConfig, item: ProductObservation) -> None:
    item.to_price_row("live-check")
    check_identity(product, item)
    if not item.final_price:
        raise ValueError("Missing price")


def check_identity(product: ProductConfig, item: ProductObservation) -> None:
    if not item.product_name:
        raise ValueError("missing product name")

    def key(value: str) -> str:
        return re.sub("[^a-z0-9]", "", value.lower())

    name = key(item.product_name or "")
    if any(key(term) not in name for term in product.listing_terms):
        raise ValueError(f"Unexpected model or variant from {item.vendor.value}")


def parse_pages(catalog: ProductCatalog, root: Path) -> list[ProductObservation]:
    client = LocalFixtureFetcher(pages(catalog, root))
    registry = ParserRegistry()
    observations = []
    for product in catalog.products:
        if not product.enabled:
            continue
        for vendor, url in product.urls.model_dump(mode="json").items():
            result = client.fetch(FetchRequest(url=url, max_response_bytes=8_000_000))
            item = registry.get(Vendor(vendor)).parse(
                result, product_id=product.product_id, observed_at=datetime.now(UTC)
            )
            check_listing(product, item)
            observations.append(item)
    return observations
