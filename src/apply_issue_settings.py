from __future__ import annotations

import base64
import gzip
import json
import os
import re
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

from parameter_catalog import HOUSE_TYPES


ROOT = Path(__file__).resolve().parents[1]
MAX_SETTINGS_JSON_CHARS = 2_000_000
ALLOWED_ROOMS = {"Студия", *{str(value) for value in range(1, 21)}}
ALLOWED_PARAMETERS = {
    "Floors",
    "Price",
    "Description",
    "Rooms",
    "NewDevelopmentId",
    "Address",
    "ViewFromWindows",
    "PassengerElevator",
    "FreightElevator",
    "Courtyard",
    "Parking",
    "BathroomMulti",
    "CeilingHeight",
    "KitchenSpace",
    "LivingSpace",
    "RoomType",
    "HouseType",
    "Decoration",
    "ContactPhone",
    "ContactMethod",
    "BalconyOrLoggiaMulti",
    "VideoURL",
    "NDAdditionally",
}
ALLOWED_DESCRIPTION_TAGS = {"p", "br", "strong", "em", "ul", "ol", "li"}
MULTI_PARAMETERS = {
    "ViewFromWindows",
    "Courtyard",
    "Parking",
    "BathroomMulti",
    "RoomType",
    "BalconyOrLoggiaMulti",
    "NDAdditionally",
}
PARAMETER_OPTIONS = {
    "ViewFromWindows": {"Во двор", "На улицу", "На солнечную сторону"},
    "Courtyard": {"Закрытая территория", "Детская площадка", "Спортивная площадка"},
    "Parking": {
        "Подземная",
        "Наземная многоуровневая",
        "Открытая во дворе",
        "За шлагбаумом во дворе",
        "Гостевая",
    },
    "BathroomMulti": {"Раздельный", "Совмещенный"},
    "RoomType": {"Изолированные", "Смежные"},
    "BalconyOrLoggiaMulti": {"Балкон", "Лоджия"},
    "NDAdditionally": {"Гардеробная", "Панорамные окна"},
}
CONTACT_METHODS = {"По телефону и в сообщениях", "По телефону"}


def text(value: object, name: str, maximum: int, default: str = "") -> str:
    result = str(value if value is not None else default).strip()
    if not result:
        result = default
    if len(result) > maximum:
        raise ValueError(f"{name} exceeds {maximum} characters")
    return result


def string_list(
    value: object,
    name: str,
    allowed: set[str] | None = None,
    maximum: int | None = 250,
) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"{name} must be a list")
    result = list(dict.fromkeys(str(item).strip() for item in value if str(item).strip()))
    if maximum is not None and len(result) > maximum:
        raise ValueError(f"{name} contains too many values")
    if allowed is not None and not set(result).issubset(allowed):
        raise ValueError(f"{name} contains unsupported values")
    return result


def nullable_number(value: object, name: str) -> float | None:
    if value in (None, ""):
        return None
    number = float(str(value))
    if number < 0 or number > 500:
        raise ValueError(f"{name} is outside the allowed range")
    return number


def iso_date(value: object, name: str) -> str:
    result = str(value or "").strip()
    if result:
        date.fromisoformat(result)
    return result


def http_url(value: object, name: str) -> str:
    result = text(value, name, 1500)
    parsed = urlparse(result)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"{name} must be an HTTP(S) URL")
    return result


def bounded_decimal(value: object, name: str, minimum: str, maximum: str) -> str:
    try:
        result = Decimal(str(value).strip().replace(",", "."))
    except InvalidOperation as error:
        raise ValueError(f"{name} must be a number") from error
    if not result.is_finite() or result < Decimal(minimum) or result > Decimal(maximum):
        raise ValueError(f"{name} is outside the allowed range")
    return format(result.normalize(), "f")


def avito_video_url(value: object, name: str) -> str:
    result = http_url(value, name)
    parsed = urlparse(result)
    host = parsed.hostname.casefold() if parsed.hostname else ""
    vk_video = parsed.scheme == "https" and host == "vkvideo.ru" and re.fullmatch(r"/video-[^/\s?#]+/?", parsed.path)
    rutube_video = parsed.scheme == "https" and host == "rutube.ru" and re.fullmatch(r"/(?:video|shorts)/[^/\s?#]+/?", parsed.path)
    if not (vk_video or rutube_video):
        raise ValueError(f"{name} must be a VK Video or Rutube video URL")
    return result


def filters(source: dict[str, object], name: str, allowed_houses: set[str]) -> dict[str, object]:
    area_min = nullable_number(source.get("area_min"), f"{name}.area_min")
    area_max = nullable_number(source.get("area_max"), f"{name}.area_max")
    if area_min is not None and area_max is not None and area_min > area_max:
        raise ValueError(f"{name}: area_min is greater than area_max")
    include_ids = string_list(source.get("include_ids", []), f"{name}.include_ids", maximum=None)
    exclude_ids = string_list(source.get("exclude_ids", []), f"{name}.exclude_ids", maximum=None)
    floors = string_list(source.get("floors", []), f"{name}.floors")
    plan_ids = string_list(source.get("plan_ids", []), f"{name}.plan_ids")
    if any(not value.isdigit() for value in include_ids + exclude_ids):
        raise ValueError(f"{name}: lot ids must contain digits only")
    if any(not value.isdigit() or not 1 <= int(value) <= 300 for value in floors):
        raise ValueError(f"{name}: floors must contain numbers between 1 and 300")
    if any(not re.fullmatch(r"plan-[0-9a-f]{12}", value) for value in plan_ids):
        raise ValueError(f"{name}: plan_ids contains an invalid layout id")
    return {
        "house_ids": string_list(source.get("house_ids", []), f"{name}.house_ids", allowed_houses),
        "rooms": string_list(source.get("rooms", []), f"{name}.rooms", ALLOWED_ROOMS),
        "floors": floors,
        "plan_ids": plan_ids,
        "area_min": area_min,
        "area_max": area_max,
        "include_ids": include_ids,
        "exclude_ids": exclude_ids,
    }


class DescriptionHTMLValidator(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in ALLOWED_DESCRIPTION_TAGS or attrs:
            raise ValueError("Description contains unsupported HTML")
        if tag != "br":
            self.stack.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "br" or attrs:
            raise ValueError("Description contains unsupported HTML")

    def handle_endtag(self, tag: str) -> None:
        if tag == "br":
            return
        if not self.stack or self.stack.pop() != tag:
            raise ValueError("Description contains incorrectly nested HTML")

    def finish(self) -> None:
        if self.stack:
            raise ValueError("Description contains unclosed HTML tags")


def description_template(value: object, name: str) -> str:
    result = str(value or "").strip()
    if not result:
        raise ValueError(f"{name} must not be empty")
    if len(result) > 12000:
        raise ValueError(f"{name} exceeds the template limit")
    validator = DescriptionHTMLValidator()
    validator.feed(result)
    validator.close()
    validator.finish()
    without_shortcodes = re.sub(r"\{\{[A-Za-z][A-Za-z0-9_:-]{0,63}\}\}", "", result)
    if "{{" in without_shortcodes or "}}" in without_shortcodes:
        raise ValueError(f"{name} contains an invalid shortcode")
    return result


def parameter_value(tag: str, value: object, name: str) -> object:
    if tag not in ALLOWED_PARAMETERS:
        raise ValueError(f"{name} contains an unsupported parameter: {tag}")
    if tag == "Description":
        return description_template(value, name)
    if tag == "Floors":
        count = str(value).strip()
        if not re.fullmatch(r"[1-9][0-9]*", count) or int(count) > 9007199254740991:
            raise ValueError(f"{name}: этажность должна быть целым числом больше нуля")
        return count
    if tag == "Price":
        amount = re.sub(r"[ \u00a0\u202f]", "", str(value).strip())
        if not re.fullmatch(r"[1-9][0-9]*", amount) or int(amount) > 9007199254740991:
            raise ValueError(f"{name}: укажите цену в целых рублях больше нуля")
        return amount
    if tag == "Rooms":
        if str(value).strip().casefold() == "студия":
            return "Студия"
        result = int(str(value))
        if result < 1 or result > 5:
            raise ValueError(f"{name} is outside the allowed range")
        return str(result)
    if tag in {"NewDevelopmentId", "Address"}:
        result = text(value, name, 200 if tag == "NewDevelopmentId" else 500)
        if not result:
            raise ValueError(f"{name} must not be empty")
        return result
    if tag == "VideoURL":
        return avito_video_url(value, name)
    if tag in MULTI_PARAMETERS:
        values = string_list(value, name)
        if not values or len(values) > 12:
            raise ValueError(f"{name} must contain between 1 and 12 values")
        if not set(values).issubset(PARAMETER_OPTIONS[tag]):
            raise ValueError(f"{name} contains an unsupported value")
        return values
    if tag in {"PassengerElevator", "FreightElevator"}:
        result = int(str(value))
        if result < 1 or result > 8:
            raise ValueError(f"{name} is outside the allowed range")
        return str(result)
    if tag == "ContactPhone":
        phone = text(value, name, 40)
        if not re.fullmatch(r"\+?[0-9 ()-]+", phone) or not 7 <= sum(c.isdigit() for c in phone) <= 15:
            raise ValueError(f"{name}: проверьте контактный телефон")
        return phone
    if tag == "HouseType":
        result = str(value).strip()
        if result not in HOUSE_TYPES:
            raise ValueError(f"{name}: выберите тип дома из списка")
        return result
    if tag == "Decoration":
        result = str(value).strip()
        if result not in {"Без отделки", "Предчистовая", "Чистовая"}:
            raise ValueError(f"{name}: недопустимая отделка")
        return result
    if tag == "ContactMethod":
        result = str(value).strip()
        if result not in CONTACT_METHODS:
            raise ValueError(f"{name} contains an unsupported value")
        return result
    ranges = {
        "CeilingHeight": ("2", "10"),
        "KitchenSpace": ("2", "100"),
        "LivingSpace": ("5", "5000"),
    }
    minimum, maximum = ranges[tag]
    return bounded_decimal(value, name, minimum, maximum)


def settings_map(value: object, name: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be an object")
    return {
        str(tag): parameter_value(str(tag), item, f"{name}.{tag}")
        for tag, item in value.items()
    }


def image_settings(value: object, allowed_houses: set[str], project_slug: str) -> dict[str, object]:
    source = value if isinstance(value, dict) else {}
    raw_overrides = source.get("lot_overrides", {})
    if not isinstance(raw_overrides, dict):
        raise ValueError("image_settings.lot_overrides must be an object")
    overrides: dict[str, object] = {}
    for lot_id, raw in raw_overrides.items():
        lot_id = str(lot_id)
        if not lot_id.isdigit() or not isinstance(raw, dict):
            raise ValueError("Invalid image lot override")
        added = raw.get("added", [])
        if not isinstance(added, list) or len(added) > 20:
            raise ValueError(f"image_settings.lot_overrides.{lot_id}.added is invalid")
        clean_added = []
        for index, item in enumerate(added, start=1):
            if not isinstance(item, dict):
                raise ValueError(f"Added image {index} for lot {lot_id} is invalid")
            image_id = text(item.get("id"), "image id", 80)
            if not re.fullmatch(r"[A-Za-z0-9_-]+", image_id):
                raise ValueError(f"Added image {index} for lot {lot_id} has an invalid id")
            clean_item = {"id": image_id, "url": http_url(item.get("url"), "image url")}
            if item.get("name"):
                clean_item["name"] = str(item.get("name"))[:120]
            path = str(item.get("path") or "").strip()
            if path:
                legacy = rf"uploads/{re.escape(project_slug)}/{re.escape(lot_id)}/{re.escape(image_id)}\.(?:jpg|jpeg|png|webp)"
                library = rf"uploads/{re.escape(project_slug)}/library/{re.escape(image_id)}\.(?:jpg|jpeg|png|webp)"
                material = r"assets/[A-Za-z0-9][A-Za-z0-9._/-]*\.(?:jpg|jpeg|png|webp)"
                if not (re.fullmatch(legacy, path, flags=re.IGNORECASE) or re.fullmatch(library, path, flags=re.IGNORECASE) or re.fullmatch(material, path, flags=re.IGNORECASE)):
                    raise ValueError(f"Added image {index} for lot {lot_id} has an invalid managed path")
                clean_item["path"] = path
            clean_added.append(clean_item)
        overrides[lot_id] = {
            "order": string_list(raw.get("order", []), "image order"),
            "hidden": string_list(raw.get("hidden", []), "hidden images"),
            "added": clean_added,
        }
    raw_rules = source.get("bulk_rules", [])
    if not isinstance(raw_rules, list) or len(raw_rules) > 30:
        raise ValueError("image_settings.bulk_rules must be a list with no more than 30 items")
    rules = []
    for index, raw in enumerate(raw_rules, start=1):
        if not isinstance(raw, dict):
            raise ValueError(f"Image rule {index} must be an object")
        rule = {
            "id": text(raw.get("id"), f"Image rule {index} id", 64),
            "name": text(raw.get("name"), f"Image rule {index} name", 80, "Перестановка изображений"),
            "enabled": bool(raw.get("enabled", True)),
            **filters(raw, f"Image rule {index}", allowed_houses),
        }
        if not re.fullmatch(r"[A-Za-z0-9_-]+", str(rule["id"])):
            raise ValueError(f"Image rule {index} has an invalid id")
        action = str(raw.get("action") or "move")
        if action == "add":
            raw_images = raw.get("images", [])
            if not isinstance(raw_images, list) or not 1 <= len(raw_images) <= 20:
                raise ValueError(f"Image rule {index} must contain from 1 to 20 images")
            clean_images = []
            for image_index, item in enumerate(raw_images, start=1):
                if not isinstance(item, dict):
                    raise ValueError(f"Image rule {index} image {image_index} is invalid")
                image_id = text(item.get("id"), f"Image rule {index} image id", 80)
                if not re.fullmatch(r"(?:bulk|lib|asset)-[A-Za-z0-9_-]+", image_id):
                    raise ValueError(f"Image rule {index} image {image_index} has an invalid id")
                path = text(item.get("path"), f"Image rule {index} image path", 260)
                legacy = rf"uploads/{re.escape(project_slug)}/bulk/{re.escape(image_id)}\.(?:jpg|jpeg|png|webp)"
                library = rf"uploads/{re.escape(project_slug)}/library/{re.escape(image_id)}\.(?:jpg|jpeg|png|webp)"
                material = r"assets/[A-Za-z0-9][A-Za-z0-9._/-]*\.(?:jpg|jpeg|png|webp)"
                if not (re.fullmatch(legacy, path, flags=re.IGNORECASE) or re.fullmatch(library, path, flags=re.IGNORECASE) or re.fullmatch(material, path, flags=re.IGNORECASE)):
                    raise ValueError(f"Image rule {index} image {image_index} has an invalid managed path")
                clean_images.append({
                    "id": image_id,
                    "url": http_url(item.get("url"), f"Image rule {index} image url"),
                    "path": path,
                    "name": str(item.get("name") or "Изображение")[:120],
                })
            position_mode = str(raw.get("position_mode") or "end")
            if position_mode not in {"start", "end", "position"}:
                raise ValueError(f"Image rule {index} has an invalid position mode")
            position = int(raw.get("position") or 1)
            if position_mode == "position" and not 1 <= position <= 40:
                raise ValueError(f"Image rule {index} contains an invalid position")
            rule.update({"action": "add", "images": clean_images, "position_mode": position_mode, "position": position})
        elif action == "hide":
            raw_image_ids = raw.get("image_ids", [])
            if not isinstance(raw_image_ids, list) or not 1 <= len(raw_image_ids) <= 40:
                raise ValueError(f"Image rule {index} must contain from 1 to 40 image ids")
            clean_image_ids = []
            for image_id in raw_image_ids:
                clean_id = text(image_id, f"Image rule {index} image id", 80)
                if not re.fullmatch(r"[A-Za-z0-9_-]+", clean_id):
                    raise ValueError(f"Image rule {index} has an invalid image id")
                if clean_id not in clean_image_ids:
                    clean_image_ids.append(clean_id)
            rule.update({"action": "hide", "image_ids": clean_image_ids})
        elif action == "move":
            rule["from_position"] = int(raw.get("from_position", 0))
            rule["to_position"] = int(raw.get("to_position", 0))
            if not 1 <= rule["from_position"] <= 40 or not 1 <= rule["to_position"] <= 40:
                raise ValueError(f"Image rule {index} contains an invalid position")
        else:
            raise ValueError(f"Image rule {index} has an invalid action")
        rules.append(rule)
    return {"lot_overrides": overrides, "bulk_rules": rules}


def price_baselines(source: dict) -> dict[str, str]:
    prices = source.get("price_baselines", {})
    if not isinstance(prices, dict):
        raise ValueError("Invalid source price history")
    result = {}
    for key, amount in prices.items():
        if not str(key).isdigit() or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", str(amount)):
            raise ValueError("Invalid source price record")
        result[str(key)] = str(amount)
    return result


def parameter_settings(value: object, allowed_houses: set[str]) -> dict[str, object]:
    source = value if isinstance(value, dict) else {}
    raw_lots = source.get("lot_values", {})
    if not isinstance(raw_lots, dict):
        raise ValueError("parameter_settings.lot_values must be an object")
    lots = {}
    for lot_id, values in raw_lots.items():
        lot_id = str(lot_id)
        if not lot_id.isdigit():
            raise ValueError("Invalid parameter lot id")
        lots[lot_id] = settings_map(values, f"parameter_settings.lot_values.{lot_id}")
    raw_rules = source.get("bulk_rules", [])
    if not isinstance(raw_rules, list):
        raise ValueError("parameter_settings.bulk_rules must be a list")
    rules = []
    for index, raw in enumerate(raw_rules, start=1):
        if not isinstance(raw, dict):
            raise ValueError(f"Parameter rule {index} must be an object")
        rule = {
            "id": text(raw.get("id"), f"Parameter rule {index} id", 64),
            "name": text(raw.get("name"), f"Parameter rule {index} name", 80, "Массовые параметры"),
            "enabled": bool(raw.get("enabled", True)),
            "values": settings_map(raw.get("values", {}), f"Parameter rule {index}.values"),
            **filters(raw, f"Parameter rule {index}", allowed_houses),
        }
        if not re.fullmatch(r"[A-Za-z0-9_-]+", str(rule["id"])):
            raise ValueError(f"Parameter rule {index} has an invalid id")
        if "Price" in rule["values"] and raw.get("price_baselines"):
            rule["price_baselines"] = price_baselines(raw)
        rules.append(rule)
    result = {"lot_values": lots, "bulk_rules": rules}
    baselines = {key: price for key, price in price_baselines(source).items() if "Price" in lots.get(key, {})}
    if baselines:
        result["price_baselines"] = baselines
    mappings = source.get("housing_map", {})
    if not isinstance(mappings, dict):
        raise ValueError("Invalid Avito housing map")
    confirmed = {}
    for key, entry in mappings.items():
        if not re.fullmatch(r"[a-f0-9]{64}", str(key)) or not isinstance(entry, dict):
            raise ValueError("Invalid Avito housing group")
        ids = {field: str(entry.get(field, "")) for field in ("development_id", "housing_id")}
        if any(not re.fullmatch(r"[1-9][0-9]{0,17}", code) for code in ids.values()):
            raise ValueError("Invalid Avito development or housing id")
        confirmed[key] = ids
    if confirmed:
        result["housing_map"] = confirmed
    return result


def pending_upload_deletions(value: object, project_slug: str) -> list[dict[str, str]]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 50:
        raise ValueError("pending_upload_deletions must be a list with no more than 50 items")
    result: list[dict[str, str]] = []
    for index, item in enumerate(value, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"Pending upload deletion {index} is invalid")
        lot_id = text(item.get("lot"), "upload deletion lot", 20)
        image_id = text(item.get("id"), "upload deletion image id", 80)
        path = text(item.get("path"), "upload deletion path", 260)
        if not lot_id.isdigit() or not re.fullmatch(r"add-[A-Za-z0-9_-]+", image_id):
            raise ValueError(f"Pending upload deletion {index} has invalid identifiers")
        expected = rf"uploads/{re.escape(project_slug)}/{re.escape(lot_id)}/{re.escape(image_id)}\.(?:jpg|jpeg|png|webp)"
        if not re.fullmatch(expected, path, flags=re.IGNORECASE):
            raise ValueError(f"Pending upload deletion {index} is outside the managed upload folder")
        result.append({"lot": lot_id, "id": image_id, "path": path})
    return result


def hex_color(value: object, name: str, fallback: str = "") -> str:
    candidate = str(value if value not in (None, "") else fallback).strip().upper()
    if re.fullmatch(r"[0-9A-F]{6}", candidate):
        candidate = "#" + candidate
    if not re.fullmatch(r"#[0-9A-F]{6}", candidate):
        raise ValueError(f"{name} must be a HEX color in #RRGGBB format")
    return candidate


def material_settings(value: object, project_dir: Path, config: dict[str, object]) -> dict[str, object]:
    source = value if isinstance(value, dict) else {}
    brand = config.get("brand") if isinstance(config.get("brand"), dict) else {}
    assets_dir = (project_dir / "assets").resolve()
    result: dict[str, object] = {}
    for role, fallback in (
        ("logo", str(brand.get("logo") or "logo.svg")),
        ("key_render", str(brand.get("key_render") or "key-render.jpg")),
    ):
        filename = text(source.get(role), f"material_settings.{role}", 180, fallback).replace("\\", "/")
        if filename.startswith("/") or ".." in Path(filename).parts or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", filename):
            raise ValueError(f"material_settings.{role} contains an unsafe path")
        if Path(filename).suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp", ".svg"}:
            raise ValueError(f"material_settings.{role} has an unsupported file type")
        target = (assets_dir / filename).resolve()
        if assets_dir not in target.parents or not target.is_file():
            raise ValueError(f"material_settings.{role} does not exist")
        result[role] = filename
    background_render = str(source.get("background_render") or brand.get("background_render") or "").strip().replace("\\", "/")
    if background_render:
        if background_render.startswith("/") or ".." in Path(background_render).parts or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", background_render):
            raise ValueError("material_settings.background_render contains an unsafe path")
        if Path(background_render).suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
            raise ValueError("material_settings.background_render has an unsupported file type")
        background_target = (assets_dir / background_render).resolve()
        if assets_dir not in background_target.parents or not background_target.is_file():
            raise ValueError("material_settings.background_render does not exist")
    result["background_render"] = background_render
    color_roles = {
        "primary_color": hex_color(source.get("primary_color"), "material_settings.primary_color", str(brand.get("green") or "#000000")),
        "background_color": hex_color(source.get("background_color"), "material_settings.background_color", str(brand.get("background_color") or brand.get("green") or "#000000")),
        "text_color": hex_color(source.get("text_color"), "material_settings.text_color", str(brand.get("text_color") or brand.get("white") or "#FFFFFF")),
        "subtitle_color": hex_color(source.get("subtitle_color"), "material_settings.subtitle_color", str(brand.get("subtitle_color") or brand.get("gray") or "#9B9B9B")),
        "promotion_frame_color": hex_color(source.get("promotion_frame_color"), "material_settings.promotion_frame_color", str(brand.get("promotion_frame_color") or brand.get("green") or "#000000")),
        "promotion_text_color": hex_color(source.get("promotion_text_color"), "material_settings.promotion_text_color", str(brand.get("promotion_text_color") or brand.get("text_color") or brand.get("white") or "#FFFFFF")),
    }
    fallback_palette = brand.get("palette")
    if not isinstance(fallback_palette, list) or not fallback_palette:
        fallback_palette = [
            {"name": "Основной", "value": brand.get("green")},
            {"name": "Акцент", "value": brand.get("gold")},
            {"name": "Серый", "value": brand.get("gray", "#9B9B9B")},
            {"name": "Белый", "value": brand.get("white", "#FFFFFF")},
        ]
    raw_palette = source.get("palette") if "palette" in source else fallback_palette
    if not isinstance(raw_palette, list) or not 1 <= len(raw_palette) <= 24:
        raise ValueError("material_settings.palette must contain from 1 to 24 colors")
    palette: list[dict[str, str]] = []
    seen: set[str] = set()
    for index, item in enumerate(raw_palette, start=1):
        color = item if isinstance(item, dict) else {"value": item}
        color_value = hex_color(color.get("value"), f"material_settings.palette[{index}].value")
        if color_value in seen:
            raise ValueError("material_settings.palette contains duplicate colors")
        seen.add(color_value)
        palette.append({
            "name": text(color.get("name"), f"material_settings.palette[{index}].name", 48, f"Цвет {index}"),
            "value": color_value,
        })
    for role, color_value in color_roles.items():
        if color_value not in seen:
            if len(palette) >= 24:
                raise ValueError(f"material_settings.{role} must be present in the palette")
            palette.append({"name": role.replace("_color", "").replace("_", " ").title(), "value": color_value})
            seen.add(color_value)
        result[role] = color_value
    result["palette"] = palette
    return result


def card_settings(value: object, config: dict[str, object]) -> dict[str, bool]:
    source = value if isinstance(value, dict) else {}
    brand = config.get("brand") if isinstance(config.get("brand"), dict) else {}
    result: dict[str, bool] = {}
    defaults = {
        "show_key_render": brand.get("show_key_render", True) is not False,
        "show_house_badge": brand.get("show_house_badge", True) is not False,
        "show_decoration": brand.get("show_decoration", True) is not False,
        "show_logo_panel": brand.get("show_logo_panel", brand.get("logo_panel") == "light") is True,
    }
    for field in ("show_key_render", "show_house_badge", "show_decoration", "show_logo_panel"):
        if field in source and not isinstance(source[field], bool):
            raise ValueError(f"card_settings.{field} must be a boolean")
        result[field] = source.get(field, defaults[field]) is True
    return result


def promotion_signature(
    item: dict[str, object], rules: list[dict[str, object]], today: str
) -> tuple[str, str] | None:
    item_id = str(item.get("id") or "")
    house_id = str(item.get("house_id") or "")
    rooms = str(item.get("rooms") or "")
    floor = str(item.get("floor") or "")
    source_values = item.get("source_values") if isinstance(item.get("source_values"), dict) else {}
    apartment_number = str(source_values.get("ApartmentNumber") or "")
    area = float(str(item.get("area") or 0))
    for rule in rules:
        if not rule.get("enabled"):
            continue
        starts_at = str(rule.get("starts_at") or "")
        ends_at = str(rule.get("ends_at") or "")
        if starts_at and today < starts_at:
            continue
        if ends_at and today > ends_at:
            continue
        if item_id in {str(value) for value in rule.get("exclude_ids", [])}:
            continue
        included = {str(value) for value in rule.get("include_ids", [])}
        if included and item_id not in included:
            continue
        houses = {str(value) for value in rule.get("house_ids", [])}
        if houses and house_id not in houses:
            continue
        room_values = {str(value) for value in rule.get("rooms", [])}
        if room_values and rooms not in room_values:
            continue
        floors = {str(value) for value in rule.get("floors", [])}
        if floors and floor not in floors:
            continue
        apartment_numbers = {str(value) for value in rule.get("apartment_numbers", [])}
        if apartment_numbers and apartment_number not in apartment_numbers:
            continue
        if rule.get("area_min") is not None and area < float(str(rule["area_min"])):
            continue
        if rule.get("area_max") is not None and area > float(str(rule["area_max"])):
            continue
        return str(rule.get("label") or "Акция"), str(rule.get("text") or "")
    return None


def promotion_render_ids(
    previous_rules: list[dict[str, object]],
    selected_rules: list[dict[str, object]],
    project_slug: str,
) -> list[str] | None:
    inventory_root = os.environ.get("PUBLISHED_INVENTORY_ROOT", "").strip()
    if not inventory_root:
        return None
    inventory_path = Path(inventory_root) / "projects" / project_slug / "inventory.json"
    if not inventory_path.is_file():
        return None
    inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
    items = inventory.get("items") if isinstance(inventory, dict) else None
    if not isinstance(items, list):
        return None
    today = date.today().isoformat()
    return [
        str(item.get("id"))
        for item in items
        if isinstance(item, dict)
        and item.get("id") is not None
        and promotion_signature(item, previous_rules, today)
        != promotion_signature(item, selected_rules, today)
    ]


def card_parameter_values(item: dict[str, object], settings: object) -> tuple[str, str, str, str]:
    total_floors = str((item.get("source_values") or {}).get("Floors", ""))
    price = str((item.get("source_values") or {}).get("Price", ""))
    source = settings if isinstance(settings, dict) else {}
    value = str(item.get("rooms") or "")
    decoration = str(item.get("decoration") or "Без отделки")
    item_id = str(item.get("id") or "")
    house_id = str(item.get("house_id") or "")
    floor = str(item.get("floor") or "")
    plan = str(item.get("plan_id") or "")
    area = float(str(item.get("area") or 0))
    for rule in source.get("bulk_rules", []):
        if not isinstance(rule, dict) or rule.get("enabled") is False:
            continue
        if item_id in {str(entry) for entry in rule.get("exclude_ids", [])}:
            continue
        included = {str(entry) for entry in rule.get("include_ids", [])}
        if included and item_id not in included:
            continue
        houses = {str(entry) for entry in rule.get("house_ids", [])}
        if houses and house_id not in houses:
            continue
        rooms = {str(entry) for entry in rule.get("rooms", [])}
        if rooms and str(item.get("rooms") or "") not in rooms:
            continue
        floors = {str(entry) for entry in rule.get("floors", [])}
        if floors and floor not in floors:
            continue
        plans = {str(entry) for entry in rule.get("plan_ids", [])}
        if plans and plan not in plans:
            continue
        if rule.get("area_min") is not None and area < float(str(rule["area_min"])):
            continue
        if rule.get("area_max") is not None and area > float(str(rule["area_max"])):
            continue
        values = rule.get("values") if isinstance(rule.get("values"), dict) else {}
        if "Rooms" in values:
            value = str(values["Rooms"])
        total_floors = str(values.get("Floors", total_floors))
        price = str(values.get("Price", price))
        decoration = str(values.get("Decoration", decoration))
    lot_values = source.get("lot_values") if isinstance(source.get("lot_values"), dict) else {}
    individual = lot_values.get(item_id) if isinstance(lot_values.get(item_id), dict) else {}
    if "Rooms" in individual:
        value = str(individual["Rooms"])
    return (value, str(individual.get("Decoration", decoration)),
            str(individual.get("Floors", total_floors)), str(individual.get("Price", price)))


def card_parameter_render_ids(
    previous_settings: object,
    selected_settings: object,
    project_slug: str,
) -> list[str] | None:
    inventory_root = os.environ.get("PUBLISHED_INVENTORY_ROOT", "").strip()
    if not inventory_root:
        return None
    inventory_path = Path(inventory_root) / "projects" / project_slug / "inventory.json"
    if not inventory_path.is_file():
        return None
    inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
    items = inventory.get("items") if isinstance(inventory, dict) else None
    if not isinstance(items, list):
        return None
    return [
        str(item.get("id"))
        for item in items
        if isinstance(item, dict)
        and item.get("id") is not None
        and card_parameter_values(item, previous_settings)
        != card_parameter_values(item, selected_settings)
    ]


def validate(
    payload: object,
    allowed_houses: set[str],
    project_slug: str,
    project_dir: Path,
    config: dict[str, object],
) -> dict[str, object]:
    if not isinstance(payload, dict) or payload.get("version") not in {1, 2, 3, 4}:
        raise ValueError("Unsupported settings format")
    source_rules = payload.get("rules")
    if not isinstance(source_rules, list) or len(source_rules) > 10:
        raise ValueError("rules must be a list with no more than 10 items")
    rules: list[dict[str, object]] = []
    ids: set[str] = set()
    for index, source in enumerate(source_rules, start=1):
        if not isinstance(source, dict):
            raise ValueError(f"Rule {index} must be an object")
        rule_id = text(source.get("id"), f"Rule {index} id", 64)
        if not re.fullmatch(r"[A-Za-z0-9_-]+", rule_id):
            raise ValueError(f"Rule {index} has an invalid id")
        if rule_id in ids:
            raise ValueError(f"Duplicate rule id: {rule_id}")
        ids.add(rule_id)
        area_min = nullable_number(source.get("area_min"), "area_min")
        area_max = nullable_number(source.get("area_max"), "area_max")
        if area_min is not None and area_max is not None and area_min > area_max:
            raise ValueError(f"Rule {rule_id}: area_min is greater than area_max")
        starts_at = iso_date(source.get("starts_at"), "starts_at")
        ends_at = iso_date(source.get("ends_at"), "ends_at")
        if starts_at and ends_at and starts_at > ends_at:
            raise ValueError(f"Rule {rule_id}: starts_at is after ends_at")
        include_ids = string_list(source.get("include_ids", []), "include_ids", maximum=None)
        exclude_ids = string_list(source.get("exclude_ids", []), "exclude_ids", maximum=None)
        floors = string_list(source.get("floors", []), "floors")
        apartment_numbers = string_list(source.get("apartment_numbers", []), "apartment_numbers", maximum=1000)
        if any(not value.isdigit() for value in include_ids + exclude_ids):
            raise ValueError(f"Rule {rule_id}: lot ids must contain digits only")
        if any(not value.isdigit() or not 1 <= int(value) <= 300 for value in floors):
            raise ValueError(f"Rule {rule_id}: floors must contain numbers between 1 and 300")
        if any(len(value) > 40 for value in apartment_numbers):
            raise ValueError(f"Rule {rule_id}: apartment numbers must not exceed 40 characters")
        rules.append({
            "id": rule_id,
            "name": text(source.get("name"), "name", 80, "Акция"),
            "enabled": bool(source.get("enabled", False)),
            "label": text(source.get("label"), "label", 24, "Акция"),
            "text": text(source.get("text"), "text", 60),
            "house_ids": string_list(source.get("house_ids", []), "house_ids", allowed_houses),
            "rooms": string_list(source.get("rooms", []), "rooms", ALLOWED_ROOMS),
            "floors": floors,
            "apartment_numbers": apartment_numbers,
            "area_min": area_min,
            "area_max": area_max,
            "starts_at": starts_at,
            "ends_at": ends_at,
            "include_ids": include_ids,
            "exclude_ids": exclude_ids,
        })
    excluded_lot_ids = string_list(payload.get("excluded_lot_ids", []), "excluded_lot_ids", maximum=None)
    if any(not value.isdigit() for value in excluded_lot_ids):
        raise ValueError("excluded_lot_ids must contain digits only")
    return {
        "version": 4,
        "rules": rules,
        "excluded_lot_ids": excluded_lot_ids,
        "image_settings": image_settings(payload.get("image_settings", {}), allowed_houses, project_slug),
        "parameter_settings": parameter_settings(payload.get("parameter_settings", {}), allowed_houses),
        "material_settings": material_settings(payload.get("material_settings", {}), project_dir, config),
        "card_settings": card_settings(payload.get("card_settings", {}), config),
        "pending_upload_deletions": pending_upload_deletions(payload.get("pending_upload_deletions"), project_slug),
    }


def issue_payload(body: str) -> dict[str, object]:
    match = re.search(
        r"FEED_SETTINGS_JSON_START\s*(\{.*?\})\s*FEED_SETTINGS_JSON_END",
        body,
        flags=re.DOTALL,
    )
    if match:
        return json.loads(match.group(1))
    compressed_match = re.search(
        r"FEED_SETTINGS_GZIP_BASE64_START\s*([A-Za-z0-9+/=\s]+?)\s*FEED_SETTINGS_GZIP_BASE64_END",
        body,
        flags=re.DOTALL,
    )
    if compressed_match:
        encoded = re.sub(r"\s+", "", compressed_match.group(1))
        try:
            decoded = gzip.decompress(base64.b64decode(encoded, validate=True)).decode("utf-8")
        except (ValueError, OSError, UnicodeDecodeError) as error:
            raise ValueError("Compressed feed settings are invalid") from error
        if len(decoded) > MAX_SETTINGS_JSON_CHARS:
            raise ValueError("Compressed feed settings exceed the maximum size")
        return json.loads(decoded)
    raise ValueError("Settings JSON markers were not found in the issue body")


def main() -> None:
    body = os.environ.get("ISSUE_BODY", "")
    try:
        settings_file = os.environ.get("SETTINGS_JSON_FILE", "").strip()
        if settings_file:
            source = Path(settings_file).read_text(encoding="utf-8")
            if len(source) > MAX_SETTINGS_JSON_CHARS:
                raise ValueError("Referenced feed settings exceed the maximum size")
            payload = json.loads(source)
        else:
            payload = issue_payload(body)
        registry = json.loads((ROOT / "projects.json").read_text(encoding="utf-8"))
        project_slug = str(payload.get("project") or registry["default_project"])
        project = next((item for item in registry["projects"] if item.get("slug") == project_slug), None)
        if project is None:
            raise ValueError("Unknown project")
        project_dir = ROOT / "projects" / project_slug
        config = json.loads((project_dir / "config.json").read_text(encoding="utf-8"))
        allowed_houses = set(str(value) for value in config.get("houses", {}))
        validated = validate(payload, allowed_houses, project_slug, project_dir, config)
    except (ValueError, TypeError, json.JSONDecodeError) as error:
        raise SystemExit(f"Invalid feed settings: {error}") from error
    output = project_dir / "promotion-rules.json"
    previous = json.loads(output.read_text(encoding="utf-8")) if output.exists() else {}
    previous_materials = material_settings({}, project_dir, config)
    selected_materials = validated["material_settings"]
    previous_card_settings = card_settings({}, config)
    selected_card_settings = validated["card_settings"]
    render_material_fields = (
        "logo", "key_render", "background_render", "primary_color",
        "background_color", "text_color", "subtitle_color",
        "promotion_frame_color", "promotion_text_color",
    )
    global_render_change = any(
        previous_materials[field] != selected_materials[field]
        for field in render_material_fields
    ) or previous_card_settings != selected_card_settings
    rules_changed = previous.get("rules", []) != validated["rules"]
    card_parameters_changed = (
        previous.get("parameter_settings", {}) != validated["parameter_settings"]
    )
    affected_ids: list[str] | None = []
    if global_render_change:
        affected_ids = None
    else:
        changed_ids: set[str] = set()
        if rules_changed:
            promotion_ids = promotion_render_ids(
                previous.get("rules", []), validated["rules"], project_slug
            )
            if promotion_ids is None:
                affected_ids = None
            else:
                changed_ids.update(promotion_ids)
        if affected_ids is not None and card_parameters_changed:
            card_ids = card_parameter_render_ids(
                previous.get("parameter_settings", {}),
                validated["parameter_settings"],
                project_slug,
            )
            if card_ids is None:
                affected_ids = None
            else:
                changed_ids.update(card_ids)
        if affected_ids is not None:
            affected_ids = sorted(changed_ids)
    mode = "full" if affected_ids is None or bool(affected_ids) else "fast"
    render_ids = "all" if affected_ids is None else ",".join(affected_ids)
    if not isinstance(config.get("brand"), dict):
        raise SystemExit("Invalid project config: brand settings are missing")
    config["brand"]["logo"] = selected_materials["logo"]
    config["brand"]["key_render"] = selected_materials["key_render"]
    config["brand"]["background_render"] = selected_materials["background_render"]
    config["brand"]["green"] = selected_materials["primary_color"]
    config["brand"]["background_color"] = selected_materials["background_color"]
    config["brand"]["text_color"] = selected_materials["text_color"]
    config["brand"]["subtitle_color"] = selected_materials["subtitle_color"]
    config["brand"]["promotion_frame_color"] = selected_materials["promotion_frame_color"]
    config["brand"]["promotion_text_color"] = selected_materials["promotion_text_color"]
    config["brand"]["palette"] = selected_materials["palette"]
    config["brand"]["show_key_render"] = selected_card_settings["show_key_render"]
    config["brand"]["show_house_badge"] = selected_card_settings["show_house_badge"]
    config["brand"]["show_decoration"] = selected_card_settings["show_decoration"]
    config["brand"]["show_logo_panel"] = selected_card_settings["show_logo_panel"]
    config["brand"].pop("logo_panel", None)
    (project_dir / "config.json").write_text(
        json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    output.write_text(json.dumps(validated, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    github_output = os.environ.get("GITHUB_OUTPUT", "").strip()
    if github_output:
        with Path(github_output).open("a", encoding="utf-8") as handle:
            handle.write(f"project={project_slug}\n")
            handle.write(f"mode={mode}\n")
            handle.write(f"render_ids={render_ids}\n")
    print(json.dumps({
        "project": project_slug,
        "mode": mode,
        "render_ids": render_ids,
        "rules": len(validated["rules"]),
        "output": str(output),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
