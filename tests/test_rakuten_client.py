from __future__ import annotations

from datetime import date

import httpx
import pytest

from hotelrate.collectors.rakuten import RakutenTravelClient, RakutenTravelError
from hotelrate.collectors.rakuten.areas import AreaCode, parse_area_codes, resolve_destination
from hotelrate.config import Settings
from hotelrate.schemas import JpHotelSearchRequest

AREA_CLASS_RESPONSE = {
    "areaClasses": {
        "largeClasses": [
            {
                "largeClass": [
                    {"largeClassCode": "japan", "largeClassName": "日本"},
                    {
                        "middleClasses": [
                            {
                                "middleClass": [
                                    {
                                        "middleClassCode": "osaka",
                                        "middleClassName": "大阪府",
                                    },
                                    {
                                        "smallClasses": [
                                            {
                                                "smallClass": [
                                                    {
                                                        "smallClassCode": "shi",
                                                        "smallClassName": "大阪",
                                                    },
                                                    {
                                                        "detailClasses": [
                                                            {
                                                                "detailClass": {
                                                                    "detailClassCode": "C",
                                                                    "detailClassName": "本町",
                                                                }
                                                            },
                                                            {
                                                                "detailClass": {
                                                                    "detailClassCode": "D",
                                                                    "detailClassName": "なんば・心斎橋",
                                                                }
                                                            },
                                                        ]
                                                    },
                                                ]
                                            }
                                        ]
                                    },
                                ]
                            }
                        ]
                    },
                ]
            }
        ]
    }
}


def _request(**updates) -> JpHotelSearchRequest:
    values = {
        "checkin": date(2026, 10, 28),
        "checkout": date(2026, 10, 30),
        "adults": 1,
        "rooms": 2,
        "latitude": 34.6937,
        "longitude": 135.5023,
        "radius_km": 2.5,
        "max_price_jpy": 12000,
        "max_candidates": 20,
        "max_compare_hotels": 0,
    }
    values.update(updates)
    return JpHotelSearchRequest(**values)


def test_resolve_japanese_destination_and_explicit_path():
    area_codes = parse_area_codes(AREA_CLASS_RESPONSE)
    osaka = resolve_destination("大阪", area_codes)
    assert osaka.as_api_params() == {
        "largeClassCode": "japan",
        "middleClassCode": "osaka",
        "smallClassCode": "shi",
    }
    namba = resolve_destination("なんば", area_codes)
    assert namba.detail_class_code == "D"
    explicit = resolve_destination("japan/osaka/shi/C")
    assert explicit.as_api_params()["detailClassCode"] == "C"

    tokyo = resolve_destination(
        "東京",
        (
            AreaCode("japan", middle_class_code="tokyo", name="東京"),
            AreaCode(
                "japan",
                middle_class_code="tokyo",
                small_class_code="tokyo",
                name="東京２３区",
            ),
            AreaCode(
                "japan",
                middle_class_code="tokyo",
                small_class_code="tokyo",
                detail_class_code="A",
                name="東京駅・銀座",
            ),
        ),
    )
    assert tokyo.small_class_code == "tokyo"
    assert tokyo.detail_class_code is None


@pytest.mark.asyncio
async def test_search_vacant_builds_params_and_normalizes_japanese_hotel():
    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(dict(request.url.params))
        return httpx.Response(
            200,
            json={
                "hotels": [
                    [
                        {
                            "hotelBasicInfo": {
                                "hotelNo": 123456,
                                "hotelName": "ホテル大阪テスト",
                                "hotelMinCharge": 9800,
                                "address1": "大阪府",
                                "address2": "大阪市北区1-2-3",
                                "latitude": 34.70,
                                "longitude": 135.50,
                                "reviewAverage": 4.3,
                                "planListUrl": "https://travel.rakuten.co.jp/test",
                            }
                        },
                        {"hotelReserveInfo": {"lowestCharge": 9200}},
                        {
                            "roomInfo": [
                                {"dailyCharge": {"rakutenCharge": 9500, "total": 10100}}
                            ]
                        },
                    ]
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = RakutenTravelClient(
            Settings(
                application_id="test-application-id",
                rakuten_access_key="test-access-key",
            ),
            http_client=http_client,
        )
        candidates = await client.search_vacant(_request())

    assert captured["applicationId"] == "test-application-id"
    assert captured["formatVersion"] == "2"
    assert captured["checkinDate"] == "2026-10-28"
    assert captured["checkoutDate"] == "2026-10-30"
    assert captured["adultNum"] == "1"
    assert captured["roomNum"] == "2"
    assert captured["maxCharge"] == "12000"
    assert captured["hits"] == "20"
    assert captured["datumType"] == "1"
    assert captured["searchRadius"] == "2.5"

    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate.hotel_name == "ホテル大阪テスト"
    assert candidate.rakuten_hotel_no == 123456
    assert candidate.address == "大阪府大阪市北区1-2-3"
    assert candidate.rakuten_price_jpy == 9200
    assert candidate.review_score == 4.3
    assert candidate.cheapest_site == "rakuten"


@pytest.mark.asyncio
async def test_named_destination_uses_get_area_class_once_and_sends_access_key_header():
    area_calls = 0
    vacant_queries: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal area_calls
        assert request.headers["accessKey"] == "test-access-key"
        if request.url.path.endswith("/GetAreaClass/20140210"):
            area_calls += 1
            return httpx.Response(200, json=AREA_CLASS_RESPONSE)
        vacant_queries.append(dict(request.url.params))
        return httpx.Response(200, json={"hotels": []})

    request = _request(latitude=None, longitude=None, destination="なんば")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = RakutenTravelClient(
            Settings(
                application_id="test-application-id",
                rakuten_access_key="test-access-key",
            ),
            http_client=http_client,
        )
        await client.search_vacant(request)
        await client.search_vacant(request)

    assert area_calls == 1
    assert len(vacant_queries) == 2
    assert vacant_queries[0]["middleClassCode"] == "osaka"
    assert vacant_queries[0]["smallClassCode"] == "shi"
    assert vacant_queries[0]["detailClassCode"] == "D"


@pytest.mark.asyncio
async def test_search_vacant_raises_sanitized_error_on_api_failure():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            json={"error": "too_many_requests", "error_description": "rate limited"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = RakutenTravelClient(
            Settings(application_id="secret-value"),
            http_client=http_client,
        )
        with pytest.raises(RakutenTravelError, match="HTTP 429: rate limited") as exc_info:
            await client.search_vacant(_request())

    assert "secret-value" not in str(exc_info.value)


def test_application_id_is_required_without_network_call():
    client = RakutenTravelClient(Settings(application_id=""))
    with pytest.raises(RakutenTravelError, match="APPLICATION_ID"):
        client.build_params(_request())


def test_radius_rejects_more_than_one_decimal_place():
    with pytest.raises(ValueError, match="one decimal place"):
        _request(radius_km=2.55)
