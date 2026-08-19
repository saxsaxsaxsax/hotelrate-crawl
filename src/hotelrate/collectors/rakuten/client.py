from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import httpx

from hotelrate.collectors.rakuten.areas import (
    AreaCode,
    DestinationNotFoundError,
    parse_area_codes,
    resolve_destination,
)
from hotelrate.config import Settings
from hotelrate.schemas import HotelCandidate, JpHotelSearchRequest


class RakutenTravelError(RuntimeError):
    pass


class RakutenTravelClient:
    VACANT_HOTEL_SEARCH_PATH = "/Travel/VacantHotelSearch/20170426"
    GET_AREA_CLASS_PATH = "/Travel/GetAreaClass/20140210"

    def __init__(self, settings: Settings, http_client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self._http_client = http_client
        self._area_codes: tuple[AreaCode, ...] | None = None

    def build_params(
        self,
        request: JpHotelSearchRequest,
        area_codes: tuple[AreaCode, ...] | None = None,
    ) -> dict[str, str | int | float]:
        if not self.settings.application_id.strip():
            raise RakutenTravelError("APPLICATION_ID is not configured")

        params: dict[str, str | int | float] = {
            "format": "json",
            "formatVersion": 2,
            "applicationId": self.settings.application_id,
            "checkinDate": request.checkin.isoformat(),
            "checkoutDate": request.checkout.isoformat(),
            "adultNum": request.adults,
            "roomNum": request.rooms,
            "maxCharge": request.max_price_jpy,
            "hits": request.max_candidates,
            "page": 1,
            "sort": "+roomCharge",
            "responseType": "middle",
        }
        if request.latitude is not None and request.longitude is not None:
            params.update(
                {
                    "latitude": request.latitude,
                    "longitude": request.longitude,
                    "searchRadius": request.radius_km,
                    "datumType": 1,
                }
            )
        elif request.destination:
            params.update(
                resolve_destination(request.destination, area_codes).as_api_params()
            )
        return params

    async def search_vacant(self, request: JpHotelSearchRequest) -> list[HotelCandidate]:
        if not self.settings.application_id.strip():
            raise RakutenTravelError("APPLICATION_ID is not configured")
        owns_client = self._http_client is None
        client = self._http_client or httpx.AsyncClient(
            timeout=self.settings.rakuten_timeout_seconds
        )
        try:
            area_codes = None
            if (
                request.destination
                and request.latitude is None
                and request.longitude is None
            ):
                try:
                    resolve_destination(request.destination)
                except DestinationNotFoundError:
                    area_codes = await self._load_area_codes(client)
            params = self.build_params(request, area_codes)
            payload = await self._get_json(
                client,
                path=self.VACANT_HOTEL_SEARCH_PATH,
                params=params,
                operation="VacantHotelSearch",
            )

            candidates = [
                candidate
                for hotel in payload.get("hotels") or []
                if (candidate := self._normalize_hotel(hotel)) is not None
                and (
                    candidate.rakuten_price_jpy is None
                    or candidate.rakuten_price_jpy <= request.max_price_jpy
                )
            ]
            return candidates[: request.max_candidates]
        finally:
            if owns_client:
                await client.aclose()

    async def _load_area_codes(self, client: httpx.AsyncClient) -> tuple[AreaCode, ...]:
        if self._area_codes is not None:
            return self._area_codes
        payload = await self._get_json(
            client,
            path=self.GET_AREA_CLASS_PATH,
            params={
                "format": "json",
                "formatVersion": 2,
                "applicationId": self.settings.application_id,
            },
            operation="GetAreaClass",
        )
        self._area_codes = parse_area_codes(payload)
        if not self._area_codes:
            raise RakutenTravelError("Rakuten GetAreaClass returned no area codes")
        return self._area_codes

    async def _get_json(
        self,
        client: httpx.AsyncClient,
        *,
        path: str,
        params: dict[str, str | int | float],
        operation: str,
    ) -> dict[str, Any]:
        url = f"{self.settings.rakuten_api_base_url.rstrip('/')}{path}"
        headers = {}
        if self.settings.rakuten_access_key.strip():
            headers["accessKey"] = self.settings.rakuten_access_key
        try:
            response = await client.get(url, params=params, headers=headers)
        except httpx.HTTPError as exc:
            raise RakutenTravelError(
                f"Rakuten Travel {operation} request failed: {exc.__class__.__name__}"
            ) from exc

        try:
            payload = response.json()
        except ValueError as exc:
            raise RakutenTravelError(
                f"Rakuten Travel {operation} returned invalid JSON"
            ) from exc

        if response.status_code >= 400:
            detail = self._api_error_detail(payload)
            raise RakutenTravelError(
                f"Rakuten Travel {operation} returned HTTP {response.status_code}: {detail}"
            )
        if isinstance(payload, dict) and payload.get("error"):
            raise RakutenTravelError(self._api_error_detail(payload))
        if not isinstance(payload, dict):
            raise RakutenTravelError(
                f"Rakuten Travel {operation} returned an unexpected response"
            )
        return payload

    @staticmethod
    def _api_error_detail(payload: Any) -> str:
        if not isinstance(payload, dict):
            return "unknown error"
        return str(
            payload.get("error_description")
            or payload.get("error")
            or "unknown error"
        )

    @classmethod
    def _normalize_hotel(cls, raw_hotel: Any) -> HotelCandidate | None:
        sections = list(cls._iter_sections(raw_hotel))
        basic = cls._first_section(sections, "hotelBasicInfo")
        if not basic:
            return None

        hotel_no = cls._to_int(basic.get("hotelNo"))
        hotel_name = str(basic.get("hotelName") or "").strip()
        if hotel_no is None or not hotel_name:
            return None

        reserve = cls._first_section(sections, "hotelReserveInfo") or {}
        price_values: list[int] = []
        for value in (reserve.get("lowestCharge"), basic.get("hotelMinCharge")):
            parsed = cls._to_int(value)
            if parsed is not None and parsed > 0:
                price_values.append(parsed)

        rakuten_url = str(
            basic.get("planListUrl") or basic.get("hotelInformationUrl") or ""
        ).strip() or None
        for section in sections:
            room_info = section.get("roomInfo") if isinstance(section, dict) else None
            for room_part in cls._iter_sections(room_info):
                room_basic = room_part.get("roomBasicInfo")
                if isinstance(room_basic, dict) and not rakuten_url:
                    rakuten_url = str(room_basic.get("reserveUrl") or "").strip() or None
                daily = room_part.get("dailyCharge")
                if isinstance(daily, dict):
                    for key in ("total", "rakutenCharge"):
                        parsed = cls._to_int(daily.get(key))
                        if parsed is not None and parsed > 0:
                            price_values.append(parsed)

        address = "".join(
            str(part or "").strip()
            for part in (basic.get("address1"), basic.get("address2"))
        )
        latitude = cls._to_float(basic.get("latitude"))
        longitude = cls._to_float(basic.get("longitude"))
        review_score = cls._to_float(basic.get("reviewAverage"))
        rakuten_price = min(price_values) if price_values else None

        return HotelCandidate(
            hotel_name=hotel_name,
            rakuten_hotel_no=hotel_no,
            address=address,
            latitude=latitude,
            longitude=longitude,
            rakuten_price_jpy=rakuten_price,
            review_score=review_score,
            rakuten_url=rakuten_url,
            cheapest_price_jpy=rakuten_price,
            cheapest_site="rakuten" if rakuten_price is not None else None,
        )

    @classmethod
    def _iter_sections(cls, value: Any) -> Iterable[dict[str, Any]]:
        if isinstance(value, dict):
            yield value
        elif isinstance(value, list):
            for item in value:
                yield from cls._iter_sections(item)

    @staticmethod
    def _first_section(
        sections: list[dict[str, Any]], key: str
    ) -> dict[str, Any] | None:
        for section in sections:
            value = section.get(key)
            if isinstance(value, dict):
                return value
        return None

    @staticmethod
    def _to_int(value: Any) -> int | None:
        if value is None or isinstance(value, bool):
            return None
        try:
            return int(float(str(value).replace(",", "")))
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _to_float(value: Any) -> float | None:
        if value is None or isinstance(value, bool):
            return None
        try:
            return float(str(value).replace(",", ""))
        except (TypeError, ValueError):
            return None
