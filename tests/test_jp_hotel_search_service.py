from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from hotelrate.collectors.rakuten import RakutenTravelError
from hotelrate.config import Settings
from hotelrate.schemas import (
    BatchQuoteResponse,
    HotelCandidate,
    JpHotelSearchRequest,
    LiveOffer,
    LivePlatformResult,
    LiveQuoteResponse,
    Platform,
)
from hotelrate.services.jp_hotel_search import JpHotelSearchService


def _request(**updates) -> JpHotelSearchRequest:
    values = {
        "checkin": date(2026, 10, 28),
        "checkout": date(2026, 10, 30),
        "destination": "大阪",
        "adults": 1,
        "rooms": 2,
        "max_price_jpy": 12000,
        "max_candidates": 20,
        "max_compare_hotels": 1,
        "platforms": [Platform.BOOKING],
    }
    values.update(updates)
    return JpHotelSearchRequest(**values)


class StubRakuten:
    def __init__(self, candidates=None, error: Exception | None = None) -> None:
        self.candidates = candidates or []
        self.error = error

    async def search_vacant(self, request):
        if self.error:
            raise self.error
        return self.candidates


class StubQuoteService:
    def __init__(self) -> None:
        self.received = None

    async def batch_quote(self, request):
        self.received = request
        quote_request = request.hotels[0]
        return BatchQuoteResponse(
            total_hotels=1,
            successful=1,
            failed=0,
            results=[
                LiveQuoteResponse(
                    request=quote_request,
                    results=[
                        LivePlatformResult(
                            platform=Platform.BOOKING,
                            selected_url="https://booking.example/hotel",
                            offers=[
                                LiveOffer(
                                    room_name="ツイン",
                                    final_price=Decimal(8500),
                                    base_price=Decimal(8000),
                                    tax_fee=Decimal(500),
                                    currency="JPY",
                                    mode="demo",
                                )
                            ],
                        )
                    ],
                )
            ],
        )


@pytest.mark.asyncio
async def test_search_compares_only_bounded_shortlist_and_aggregates_cheapest():
    candidates = [
        HotelCandidate(
            hotel_name="高いホテル",
            rakuten_hotel_no=1,
            rakuten_price_jpy=11000,
        ),
        HotelCandidate(
            hotel_name="安いホテル",
            rakuten_hotel_no=2,
            rakuten_price_jpy=9000,
            address="大阪府大阪市",
        ),
    ]
    quote_service = StubQuoteService()
    service = JpHotelSearchService(
        Settings(demo_mode=True),
        rakuten_client=StubRakuten(candidates),
        quote_service=quote_service,
    )

    response = await service.search(_request())

    assert response.discovered_count == 2
    assert response.compared_count == 1
    assert quote_service.received is not None
    assert len(quote_service.received.hotels) == 1
    assert quote_service.received.hotels[0].hotel_name == "安いホテル"
    assert quote_service.received.hotels[0].rooms == 2
    assert quote_service.received.hotels[0].currency == "JPY"

    compared = response.candidates[0]
    assert compared.compared is True
    assert compared.ota_rates[0].platform == Platform.BOOKING
    assert compared.ota_rates[0].price_jpy == 8500
    assert compared.cheapest_price_jpy == 8500
    assert compared.cheapest_site == "booking"
    assert response.candidates[1].compared is False


@pytest.mark.asyncio
async def test_rakuten_failure_returns_structured_error_without_calling_ota():
    quote_service = StubQuoteService()
    service = JpHotelSearchService(
        Settings(demo_mode=True),
        rakuten_client=StubRakuten(error=RakutenTravelError("rate limited")),
        quote_service=quote_service,
    )

    response = await service.search(_request())

    assert response.rakuten_status == "error"
    assert response.rakuten_error == "rate limited"
    assert response.candidates == []
    assert response.warnings
    assert quote_service.received is None
