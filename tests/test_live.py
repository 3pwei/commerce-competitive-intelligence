"""Offline live-path tests. No credentials or network."""

import json
from io import BytesIO
from pathlib import Path

import pytest

from competitive_intelligence import live, reviews
from competitive_intelligence.config import load_product_catalog
from competitive_intelligence.demo import run_demo
from competitive_intelligence.fetching import FetchMethod, FetchRequest, FetchResult
from competitive_intelligence.staged_demo import run_n8n_stage

CARD = """
<div data-hook="review" id="card-one">
<span data-hook="review-star-rating">5.0 out of 5 stars</span>
<span data-hook="review-date">May 1, 2026</span>
<span data-hook="review-body">Synthetic review for the live test.</span>
</div>
"""
PAGE = """
<script type="application/ld+json">
{"@type":"Product","name":"Sony WH-1000XM5 Black",
"offers":{"price":"275.99","availability":"https://schema.org/InStock"}}
</script>
"""


class Shop:
    def __init__(
        self, card: str = "".join(CARD.replace("card-one", f"card-one-{i}") for i in range(5))
    ) -> None:
        self.card = card
        self.calls: list[str] = []

    def fetch(self, request: FetchRequest) -> FetchResult:
        self.calls.append(request.url)
        return FetchResult(
            request.url,
            request.url,
            200,
            PAGE + (self.card if "amazon.com" in request.url else ""),
            FetchMethod.DIRECT_HTTP,
        )


def test_staged_live(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    shop = Shop()
    monkeypatch.setattr(live, "DirectHttpFetcher", lambda: shop)
    graph = json.loads(Path("n8n/workflows/competitive-intelligence-processing.json").read_text())
    for node in graph["nodes"]:
        command = node["parameters"].get("command")
        if not command:
            continue
        assert "fixtureMode === false" in command and "mockLlm === false" in command
        assert "Number($execution.id)" in command
        stage = command.split(" n8n-stage ")[1].split()[0]
        run_n8n_stage(stage, tmp_path, mode="live")
    assert len(set(shop.calls)) == len(shop.calls) == 3
    data = json.loads((tmp_path / "demo_bundle.json").read_text())
    assert data["run_summary"]["mode"] == "live"
    assert data["email_content"]["subject"].startswith("[live/mock]")
    assert len(data["tgt_rows"]) == 3 and data["comment_rows"]
    assert all(float(row["Final Price"]) == 275.99 for row in data["tgt_rows"])
    assert "card-one" in (tmp_path / "stages/reviews/collected_reviews.json").read_text()
    with pytest.raises(ValueError, match="options changed"):
        run_n8n_stage("assemble-bundle", tmp_path, mode="fixture")


def test_no_review_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(live, "DirectHttpFetcher", lambda: Shop(""))
    run_n8n_stage("collect-product-pages", tmp_path, mode="live")
    with pytest.raises(ValueError, match="Missing live"):
        run_n8n_stage("collect-reviews", tmp_path, mode="live")
    assert not (tmp_path / "demo_bundle.json").exists()


def test_direct_demo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(live, "DirectHttpFetcher", Shop)
    bundle = run_demo(mode="live", live_output=tmp_path)
    assert bundle.run_summary.mode == "live" and len(bundle.stg_rows) == 3
    with pytest.raises(ValueError, match="direct HTTPS"):
        live.pages(load_product_catalog(Path("config/products.example.json")), tmp_path)


def test_chat_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    class Response(BytesIO):
        headers: dict[str, str] = {}

    def respond(request, timeout):
        assert json.loads(request.data)["messages"][0]["content"] == "hello"
        return Response(b'{"choices":[{"message":{"content":"{}"}}]}')

    monkeypatch.setenv("LLM_PROVIDER", "chat-completions")
    monkeypatch.setenv("LLM_API_URL", "https://example.invalid/chat/completions")
    monkeypatch.setenv("LLM_API_KEY", "offline-test")
    monkeypatch.setattr(reviews, "urlopen", respond)
    assert reviews.ConfiguredLLMProvider().complete("hello") == "{}"


def test_live_prices_partial_and_unavailable() -> None:
    from competitive_intelligence.fetching import FetchError
    from competitive_intelligence.price_alert import price_report

    class Partial(Shop):
        def fetch(self, request: FetchRequest) -> FetchResult:
            if "amazon.com" in request.url:
                raise FetchError("HTTP status 503")
            return super().fetch(request)

    result = price_report(Partial())
    assert len(result["prices"]) == 2
    assert "503" in result["email_content"]["html"]

    class WrongModel(Shop):
        def fetch(self, request: FetchRequest) -> FetchResult:
            return FetchResult(
                request.url,
                request.url,
                200,
                PAGE.replace("Black", "Silver"),
                FetchMethod.DIRECT_HTTP,
            )

    with pytest.raises(ValueError, match="No verified prices"):
        price_report(WrongModel())


def test_timeout_retry_and_listing_diagnostics() -> None:
    from competitive_intelligence.fetching import FetchTimeoutError
    from competitive_intelligence.price_alert import price_report

    class LocalResponse(Shop):
        def fetch(self, request: FetchRequest) -> FetchResult:
            self.calls.append(request.url)
            assert request.timeout_seconds == 20
            if "bestbuy.com" in request.url:
                raise FetchTimeoutError("timeout")
            html = "<title>Robot or Human?</title>" if "walmart.com" in request.url else "<html/>"
            return FetchResult(request.url, request.url, 200, html, FetchMethod.DIRECT_HTTP)

    source = LocalResponse()
    with pytest.raises(ValueError, match="No verified prices") as error:
        price_report(source)
    assert "missing: product_name, final_price, stock_status" in str(error.value)
    assert "possible human verification" in str(error.value)
    assert "timed out twice" in str(error.value)
    assert len(source.calls) == 4


def test_one_timeout_recovers() -> None:
    from competitive_intelligence.fetching import FetchTimeoutError
    from competitive_intelligence.price_alert import price_report

    class SlowShop(Shop):
        def fetch(self, request: FetchRequest) -> FetchResult:
            if not self.calls:
                self.calls.append(request.url)
                raise FetchTimeoutError("timeout")
            return super().fetch(request)

    source = SlowShop()
    assert len(price_report(source)["prices"]) == 3
    assert len(source.calls) == 4


def test_partial_amazon_keeps_price_without_stock() -> None:
    from competitive_intelligence.fetching import FetchTimeoutError
    from competitive_intelligence.price_alert import price_report

    class LocalShop(Shop):
        def fetch(self, request: FetchRequest) -> FetchResult:
            if "bestbuy.com" in request.url:
                raise FetchTimeoutError("timeout")
            html = PAGE.replace("InStock", "Unknown")
            if "walmart.com" in request.url:
                html = "<title>Robot or Human?</title>"
            return FetchResult(request.url, request.url, 200, html, FetchMethod.DIRECT_HTTP)

    browser = Shop()
    report = price_report(LocalShop(), browser=browser)
    assert report["status"] == "partial"
    assert report["prices"][0]["stock_status"] == "unknown"
    assert report["price_counts"] == {"sony-wh-1000xm5-black": 1}
    assert "Currency unverified" in report["email_content"]["html"]
    assert "USD" not in report["email_content"]["html"]
    assert "1 listing ·" in report["email_content"]["subject"]
    assert "Partial price report" in report["email_content"]["html"]
    assert [item["status"] for item in report["diagnostics"]] == [
        "price_only",
        "unavailable",
        "unavailable",
    ]
    assert not browser.calls


def test_browser_only_for_missing_evidence_and_stock_only_excluded() -> None:
    from competitive_intelligence.price_alert import price_report

    class DynamicShop(Shop):
        def fetch(self, request: FetchRequest) -> FetchResult:
            if "bestbuy.com" in request.url:
                return super().fetch(request)
            html = (
                PAGE.replace('"price":"275.99",', "") if "amazon.com" in request.url else "<html/>"
            )
            return FetchResult(request.url, request.url, 200, html, FetchMethod.DIRECT_HTTP)

    browser = Shop()
    report = price_report(DynamicShop(), browser=browser)
    assert len(browser.calls) == 1 and "walmart.com" in browser.calls[0]
    assert report["status"] == "comparison"
    assert len(report["prices"]) == 2
    assert report["stock_only"][0]["vendor"] == "amazon"
    assert report["diagnostics"][1]["method"] == "browser"
