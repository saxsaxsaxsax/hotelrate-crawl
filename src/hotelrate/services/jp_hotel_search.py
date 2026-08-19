from __future__ import annotations

from collections import defaultdict, deque
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from hotelrate.collectors.rakuten import RakutenTravelClient
from hotelrate.config import Settings, get_settings
from hotelrate.schemas import (
    BatchQuoteRequest,
    HotelCandidate,
    JpHotelSearchRequest,
    JpHotelSearchResponse,
    LiveQuoteRequest,
    OtaRate,
)
from hotelrate.services.live_quote_service import LiveQuoteService


class JpHotelSearchService:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        rakuten_client: RakutenTravelClient | None = None,
        quote_service: LiveQuoteService | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.rakuten = rakuten_client or RakutenTravelClient(self.settings)
        self.quote_service = quote_service or LiveQuoteService(self.settings)

    async def search(self, request: JpHotelSearchRequest) -> JpHotelSearchResponse:
        try:
            candidates = await self.rakuten.search_vacant(request)
        except Exception as exc:  # noqa: BLE001 - failures must stay isolated from OTA tools
            # This tool depends on Rakuten for candidate discovery, but failures are
            # returned as data so the existing OTA quote tools remain fully usable.
            return JpHotelSearchResponse(
                request=request,
                rakuten_status="error",
                rakuten_error=str(exc),
                warnings=[
                    (
                        "Rakuten candidate discovery failed; no OTA comparison was attempted. "
                        "Existing hotel_quote and hotel_quote_batch tools are unaffected."
                    )
                ],
            )

        candidates.sort(
            key=lambda item: (
                item.rakuten_price_jpy is None,
                item.rakuten_price_jpy or 0,
                -(item.review_score or 0),
            )
        )
        response = JpHotelSearchResponse(
            request=request,
            discovered_count=len(candidates),
            candidates=candidates,
        )

        compare_candidates = candidates[: request.max_compare_hotels]
        if not compare_candidates:
            return response

        quote_requests = [
            LiveQuoteRequest(
                hotel_name=candidate.hotel_name,
                city=request.destination or candidate.address,
                checkin=request.checkin,
                checkout=request.checkout,
                adults=request.adults,
                children=0,
                rooms=request.rooms,
                currency="JPY",
                platforms=request.platforms,
                locale="ja-JP",
                market="JP",
            )
            for candidate in compare_candidates
        ]
        batch_request = BatchQuoteRequest(
            hotels=quote_requests,
            concurrency=max(1, min(3, len(quote_requests))),
        )

        try:
            batch = await self.quote_service.batch_quote(batch_request)
        except Exception as exc:  # noqa: BLE001 - return partial Rakuten results
            message = f"OTA comparison failed: {exc}"
            response.warnings.append(message)
            for candidate in compare_candidates:
                candidate.compared = True
                candidate.comparison_error = message
            response.compared_count = len(compare_candidates)
            return response

        results_by_name: dict[str, deque[Any]] = defaultdict(deque)
        for quote in batch.results:
            results_by_name[quote.request.hotel_name].append(quote)
        errors_by_name: dict[str, deque[str]] = defaultdict(deque)
        for error in batch.errors:
            errors_by_name[str(error.get("hotel") or "")].append(
                str(error.get("error") or "unknown error")
            )

        for candidate in compare_candidates:
            candidate.compared = True
            if errors_by_name[candidate.hotel_name]:
                candidate.comparison_error = errors_by_name[candidate.hotel_name].popleft()
                continue
            if not results_by_name[candidate.hotel_name]:
                candidate.comparison_error = "OTA comparison returned no result"
                continue

            quote = results_by_name[candidate.hotel_name].popleft()
            rates: list[OtaRate] = []
            diagnoses: list[str] = []
            for platform_result in quote.results:
                jpy_offers = [
                    offer
                    for offer in platform_result.offers
                    if offer.currency.upper() == "JPY" and offer.final_price > Decimal(0)
                ]
                if not jpy_offers:
                    if platform_result.diagnosis:
                        diagnoses.append(
                            f"{platform_result.platform.value}: {platform_result.diagnosis}"
                        )
                    continue
                cheapest_offer = min(jpy_offers, key=lambda offer: offer.final_price)
                rates.append(
                    OtaRate(
                        platform=platform_result.platform,
                        price_jpy=self._jpy_int(cheapest_offer.final_price),
                        source_url=cheapest_offer.source_url or platform_result.selected_url,
                        mode=cheapest_offer.mode,
                    )
                )

            candidate.ota_rates = rates
            if not rates and diagnoses:
                candidate.comparison_error = "; ".join(diagnoses)
            self._set_cheapest(candidate)

        response.compared_count = len(compare_candidates)
        if batch.failed:
            response.warnings.append(
                f"OTA comparison failed for {batch.failed} of {batch.total_hotels} hotels."
            )
        return response

    @staticmethod
    def _jpy_int(value: Decimal) -> int:
        return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))

    @staticmethod
    def _set_cheapest(candidate: HotelCandidate) -> None:
        prices: list[tuple[int, str]] = []
        if candidate.rakuten_price_jpy is not None:
            prices.append((candidate.rakuten_price_jpy, "rakuten"))
        prices.extend((rate.price_jpy, rate.platform.value) for rate in candidate.ota_rates)
        if not prices:
            candidate.cheapest_price_jpy = None
            candidate.cheapest_site = None
            return
        candidate.cheapest_price_jpy, candidate.cheapest_site = min(prices)
