from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any


class DestinationNotFoundError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class AreaCode:
    large_class_code: str
    middle_class_code: str | None = None
    small_class_code: str | None = None
    detail_class_code: str | None = None
    name: str = ""

    def as_api_params(self) -> dict[str, str]:
        values = {
            "largeClassCode": self.large_class_code,
            "middleClassCode": self.middle_class_code,
            "smallClassCode": self.small_class_code,
            "detailClassCode": self.detail_class_code,
        }
        return {key: value for key, value in values.items() if value}


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if value is None:
        return []
    return [value]


def _child_entries(nodes: list[Any], key: str) -> list[Any]:
    for node in nodes:
        if isinstance(node, dict) and key in node:
            return _as_list(node[key])
    return []


def _info(nodes: list[Any], code_key: str) -> dict[str, Any] | None:
    for node in nodes:
        if isinstance(node, dict) and code_key in node:
            return node
    return None


def parse_area_codes(data: dict[str, Any]) -> tuple[AreaCode, ...]:
    results: list[AreaCode] = []

    large_entries = data.get("areaClasses", {}).get("largeClasses", [])
    for large_entry in _as_list(large_entries):
        large_nodes = _as_list(large_entry.get("largeClass") if isinstance(large_entry, dict) else None)
        large_info = _info(large_nodes, "largeClassCode")
        if not large_info:
            continue
        large_code = str(large_info["largeClassCode"])
        large_name = str(large_info.get("largeClassName") or "")
        results.append(AreaCode(large_class_code=large_code, name=large_name))

        for middle_entry in _child_entries(large_nodes, "middleClasses"):
            middle_nodes = _as_list(
                middle_entry.get("middleClass") if isinstance(middle_entry, dict) else None
            )
            middle_info = _info(middle_nodes, "middleClassCode")
            if not middle_info:
                continue
            middle_code = str(middle_info["middleClassCode"])
            middle_name = str(middle_info.get("middleClassName") or "")
            results.append(
                AreaCode(large_code, middle_class_code=middle_code, name=middle_name)
            )

            for small_entry in _child_entries(middle_nodes, "smallClasses"):
                small_nodes = _as_list(
                    small_entry.get("smallClass") if isinstance(small_entry, dict) else None
                )
                small_info = _info(small_nodes, "smallClassCode")
                if not small_info:
                    continue
                small_code = str(small_info["smallClassCode"])
                small_name = str(small_info.get("smallClassName") or "")
                results.append(
                    AreaCode(
                        large_code,
                        middle_class_code=middle_code,
                        small_class_code=small_code,
                        name=small_name,
                    )
                )

                for detail_entry in _child_entries(small_nodes, "detailClasses"):
                    detail_nodes = _as_list(
                        detail_entry.get("detailClass")
                        if isinstance(detail_entry, dict)
                        else None
                    )
                    detail_info = _info(detail_nodes, "detailClassCode")
                    if not detail_info:
                        continue
                    results.append(
                        AreaCode(
                            large_code,
                            middle_class_code=middle_code,
                            small_class_code=small_code,
                            detail_class_code=str(detail_info["detailClassCode"]),
                            name=str(detail_info.get("detailClassName") or ""),
                        )
                    )
    return tuple(results)


def _normalize(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold()
    return re.sub(r"[\s,，/／>＞・･_-]+", "", value)


def _without_admin_suffix(value: str) -> str:
    if value == "北海道":
        return value
    for suffix in ("都", "道", "府", "県", "市", "区"):
        if value.endswith(suffix) and len(value) > len(suffix) + 1:
            return value[: -len(suffix)]
    return value


def _area_depth(area: AreaCode) -> int:
    return sum(
        value is not None
        for value in (
            area.middle_class_code,
            area.small_class_code,
            area.detail_class_code,
        )
    )


def resolve_destination(
    destination: str,
    area_codes: tuple[AreaCode, ...] | None = None,
) -> AreaCode:
    raw = destination.strip()
    if not raw:
        raise DestinationNotFoundError("destination must not be empty")

    path_parts = [part.strip() for part in re.split(r"[/／>]", raw) if part.strip()]
    if 2 <= len(path_parts) <= 4 and _normalize(path_parts[0]) in {"japan", "日本"}:
        padded = path_parts + [None] * (4 - len(path_parts))
        return AreaCode(
            large_class_code=str(padded[0]),
            middle_class_code=padded[1],
            small_class_code=padded[2],
            detail_class_code=padded[3],
            name=raw,
        )

    query_parts = [part for part in re.split(r"[/／>,，＞]", raw) if part.strip()]
    query = _normalize(query_parts[-1])
    query_without_suffix = _without_admin_suffix(query)

    if area_codes is None:
        raise DestinationNotFoundError(
            "Named destinations require Rakuten GetAreaClass data"
        )

    ranked: list[tuple[int, AreaCode]] = []
    for area in area_codes:
        name = _normalize(area.name)
        code = _normalize(
            area.detail_class_code
            or area.small_class_code
            or area.middle_class_code
            or area.large_class_code
        )
        name_without_suffix = _without_admin_suffix(name)
        depth = _area_depth(area)
        score = 0
        if query == name or query == code:
            score = 1000
        elif query_without_suffix == name_without_suffix:
            score = 900
        elif depth == 2 and query in name:
            # Prefer a matching city/area (e.g. 東京23区) over its broad
            # prefecture parent, while avoiding an arbitrary detail district.
            score = 1000 - abs(len(query) - len(name))
        elif query in name or name in query:
            score = 700 - abs(len(query) - len(name))
        if score:
            ranked.append((score + depth * 10, area))

    if not ranked:
        raise DestinationNotFoundError(
            f"Rakuten area code not found for destination '{destination}'. "
            "Use a Japanese area name or an explicit path such as japan/osaka/shi/D."
        )
    return max(ranked, key=lambda item: item[0])[1]
