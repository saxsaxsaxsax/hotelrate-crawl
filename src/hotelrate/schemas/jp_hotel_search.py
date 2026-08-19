from __future__ import annotations

from datetime import UTC, date, datetime

from pydantic import BaseModel, Field, field_validator, model_validator

from hotelrate.schemas.rate import Platform


class JpHotelSearchRequest(BaseModel):
    checkin: date
    checkout: date
    adults: int = Field(default=1, ge=1, le=8, description="Adults per room")
    rooms: int = Field(default=1, ge=1, le=10)
    destination: str | None = Field(
        default=None,
        description=(
            "Japanese destination name or Rakuten area-code path, for example "
            "'大阪', 'なんば', or 'japan/osaka/shi/D'"
        ),
    )
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    radius_km: float = Field(default=1.0, ge=0.1, le=3.0)
    max_price_jpy: int = Field(gt=0)
    max_candidates: int = Field(default=20, ge=1, le=30)
    max_compare_hotels: int = Field(default=5, ge=0, le=10)
    platforms: list[Platform] | None = None

    @field_validator("radius_km")
    @classmethod
    def _validate_radius_precision(cls, value: float) -> float:
        if round(value, 1) != value:
            raise ValueError("radius_km supports at most one decimal place")
        return value

    @model_validator(mode="after")
    def _validate_search_location(self) -> JpHotelSearchRequest:
        has_destination = bool(self.destination and self.destination.strip())
        has_latitude = self.latitude is not None
        has_longitude = self.longitude is not None
        if has_latitude != has_longitude:
            raise ValueError("latitude and longitude must be provided together")
        if not has_destination and not (has_latitude and has_longitude):
            raise ValueError("destination or latitude/longitude is required")
        if self.checkout <= self.checkin:
            raise ValueError("checkout must be after checkin")
        return self


class OtaRate(BaseModel):
    platform: Platform
    price_jpy: int
    source_url: str | None = None
    mode: str = "parsed"


class HotelCandidate(BaseModel):
    hotel_name: str
    rakuten_hotel_no: int
    address: str = ""
    latitude: float | None = None
    longitude: float | None = None
    rakuten_price_jpy: int | None = None
    review_score: float | None = None
    rakuten_url: str | None = None
    ota_rates: list[OtaRate] = Field(default_factory=list)
    cheapest_price_jpy: int | None = None
    cheapest_site: str | None = None
    compared: bool = False
    comparison_error: str | None = None


class JpHotelSearchResponse(BaseModel):
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    request: JpHotelSearchRequest
    rakuten_status: str = "ok"
    rakuten_error: str | None = None
    discovered_count: int = 0
    compared_count: int = 0
    candidates: list[HotelCandidate] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
