from __future__ import annotations

import copy
import hashlib
import html
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlparse, urlunparse
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

from project_context import ASSETS_DIR, CONFIG_PATH, INPUT_DIR, OUTPUT_DIR, PROJECT_SLUG, ROOT, RULES_PATH, WORK_DIR

INPUT_XML = INPUT_DIR / "avito.xml"
PILOT_MANIFEST_PATH = OUTPUT_DIR / "pilot-manifest.json"
FULL_MANIFEST_PATH = OUTPUT_DIR / "full-manifest.json"
PILOT_XML_PATH = OUTPUT_DIR / "pilot-avito.xml"
FULL_XML_PATH = OUTPUT_DIR / "avito.xml"
MEDIA_PUBLIC_ROOT = os.environ.get(
    "FEED_MEDIA_PUBLIC_ROOT",
    "https://indigo-feed-studio-gateway.pages.dev/media",
).rstrip("/")


def node_text(parent: ET.Element, name: str, default: str = "") -> str:
    node = parent.find(name)
    return (node.text or default).strip() if node is not None else default


def image_urls(ad: ET.Element) -> list[str]:
    images = ad.find("Images")
    if images is None:
        return []
    result: list[str] = []
    for image in images.findall("Image"):
        url = image.attrib.get("url") or (image.text or "")
        if url:
            result.append(url.strip())
    return result


def local_plan_name(url: str) -> str:
    suffix = Path(urlparse(url).path).suffix.lower() or ".img"
    stem = Path(urlparse(url).path).stem
    return f"{stem}{suffix}"


def download(url: str, destination: Path, attempts: int = 4) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    request = Request(url, headers={"User-Agent": "novyy-gorizont-feed-generator/1.0"})
    for attempt in range(1, attempts + 1):
        try:
            with urlopen(request, timeout=60) as response:
                destination.write_bytes(response.read())
            return
        except HTTPError as error:
            retryable = error.code == 429 or 500 <= error.code < 600
            if not retryable or attempt == attempts:
                raise
        except (URLError, TimeoutError):
            if attempt == attempts:
                raise
        delay = 2 ** (attempt - 1)
        print(f"Temporary download error for {url}; retry {attempt}/{attempts} in {delay}s")
        time.sleep(delay)


def active_promotion(item: dict[str, object], rules: list[dict[str, object]], today: str) -> dict[str, str] | None:
    """Return the first enabled promotion matching the lot."""
    item_id = str(item["id"])
    house_id = str(item["house_id"])
    rooms = str(item["rooms"])
    floor = str(item.get("floor") or "")
    values = item.get("source_values") if isinstance(item.get("source_values"), dict) else {}
    apartment_number = str(values.get("ApartmentNumber") or "")
    area = float(str(item["area"] or 0))
    for rule in rules:
        if not rule.get("enabled"):
            continue
        starts_at = str(rule.get("starts_at") or "")
        ends_at = str(rule.get("ends_at") or "")
        if starts_at and today < starts_at:
            continue
        if ends_at and today > ends_at:
            continue
        excluded = {str(value) for value in rule.get("exclude_ids", [])}
        if item_id in excluded:
            continue
        included = {str(value) for value in rule.get("include_ids", [])}
        if included and item_id not in included:
            continue
        house_ids = {str(value) for value in rule.get("house_ids", [])}
        if house_ids and house_id not in house_ids:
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
        area_min = rule.get("area_min")
        area_max = rule.get("area_max")
        if area_min is not None and area < float(str(area_min)):
            continue
        if area_max is not None and area > float(str(area_max)):
            continue
        return {
            "rule_id": str(rule.get("id") or ""),
            "name": str(rule.get("name") or "Акция"),
            "label": str(rule.get("label") or "Акция"),
            "text": str(rule.get("text") or ""),
        }
    return None


def rule_matches(item: dict[str, object], rule: dict[str, object]) -> bool:
    item_id = str(item["id"])
    if item_id in {str(value) for value in rule.get("exclude_ids", [])}:
        return False
    included = {str(value) for value in rule.get("include_ids", [])}
    if included and item_id not in included:
        return False
    house_ids = {str(value) for value in rule.get("house_ids", [])}
    if house_ids and str(item["house_id"]) not in house_ids:
        return False
    rooms = {str(value) for value in rule.get("rooms", [])}
    if rooms and str(item["rooms"]) not in rooms:
        return False
    floors = {str(value) for value in rule.get("floors", [])}
    if floors and str(item["floor"]) not in floors:
        return False
    apartment_numbers = {str(value) for value in rule.get("apartment_numbers", [])}
    source = item.get("source_values") if isinstance(item.get("source_values"), dict) else {}
    if apartment_numbers and str(source.get("ApartmentNumber") or "") not in apartment_numbers:
        return False
    plans = {str(value) for value in rule.get("plan_ids", [])}
    if plans and str(item["plan_id"]) not in plans:
        return False
    area = float(str(item["area"] or 0))
    if rule.get("area_min") is not None and area < float(str(rule["area_min"])):
        return False
    if rule.get("area_max") is not None and area > float(str(rule["area_max"])):
        return False
    return True


def source_image_id(url: str) -> str:
    return "src-" + hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]


def canonical_media_url(value: object) -> str:
    """Use the direct Cloudflare Pages endpoint for public feed media.

    The branded feed used to point at feed-api.indigo-dm.ru, where requests pass
    through an additional external proxy before reaching Pages, the Worker and
    R2. Avito downloads do not need that compatibility hostname.
    """
    url = str(value or "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or parsed.path != "/media" and not parsed.path.startswith("/media/"):
        return url
    if parsed.hostname not in {"feed-api.indigo-dm.ru", "indigo-feed-studio-gateway.pages.dev"}:
        return url
    root = urlparse(MEDIA_PUBLIC_ROOT)
    suffix = parsed.path[len("/media"):]
    return urlunparse((root.scheme, root.netloc, f"{root.path.rstrip('/')}{suffix}", "", parsed.query, ""))


def file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "missing"


def renderer_digest(config: dict[str, object]) -> str:
    brand = dict(config.get("brand", {}))
    payload: dict[str, object] = {
        "renderer": {
            filename: file_digest(ROOT / "src" / filename)
            for filename in ("render_pilot.cjs", "card_layout.cjs")
        },
        "brand": brand,
        "assets": {},
    }
    for field in ("logo", "key_render", "background_render"):
        filename = str(brand.get(field) or "").strip()
        if filename:
            payload["assets"][field] = {
                "filename": filename,
                "digest": file_digest(ASSETS_DIR / filename),
            }
    source = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def card_version(item: dict[str, object], render_digest: str) -> str:
    plan_path = WORK_DIR / str(item.get("plan_file") or "")
    payload = {
        "renderer": render_digest,
        "house": str(item.get("house") or ""),
        "rooms": str(dict(item.get("feed_parameters", {})).get("Rooms", item.get("rooms", ""))),
        "area": str(item.get("area") or ""),
        "floor": str(item.get("floor") or ""),
        "floors": str(item.get("floors") or ""),
        "price": str(item.get("price") or ""),
        "decoration": str(item.get("decoration") or ""),
        "plan_url": str(item.get("plan_url") or ""),
        "plan_digest": file_digest(plan_path),
        "promotion": item.get("promotion"),
    }
    source = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def normalized_square(value: object) -> str:
    raw = str(value or "").strip().replace(",", ".")
    try:
        number = Decimal(raw)
    except InvalidOperation as error:
        raise ValueError(f"Invalid Square value: {value}") from error
    if not number.is_finite() or number <= 0:
        raise ValueError(f"Invalid Square value: {value}")
    normalized = format(number.normalize(), "f")
    return normalized.rstrip("0").rstrip(".") if "." in normalized else normalized


def plan_id(square: object) -> str:
    key = f"square:{normalized_square(square)}"
    return "plan-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


SHORTCODE_PATTERN = re.compile(r"\{\{([A-Za-z][A-Za-z0-9_:-]{0,63})\}\}")


def source_values(ad: ET.Element) -> dict[str, str]:
    values: dict[str, str] = {}
    for child in ad:
        if child.tag == "Images" or len(child):
            continue
        value = (child.text or "").strip()
        if value:
            values[str(child.tag)] = value
    return values


def render_description(
    template: object,
    item: dict[str, object],
    parameter_values: dict[str, object] | None = None,
) -> str:
    values = {str(key): str(value) for key, value in dict(item.get("source_values", {})).items()}
    values.setdefault("Description", str(item.get("source_description", "")))
    effective_values = {
        str(key): str(value)
        for key, value in (parameter_values or {}).items()
        if key != "Description"
    }
    values.update(effective_values)
    aliases = {
        "id": item.get("id", ""),
        "house": item.get("house", ""),
        "rooms": effective_values.get("Rooms", item.get("rooms", "")),
        "area": item.get("area", ""),
        "floor": item.get("floor", ""),
        "floors": effective_values.get("Floors", item.get("floors", "")),
        "price": effective_values.get("Price", item.get("price", "")),
        "decoration": effective_values.get("Decoration", item.get("decoration", "")),
    }
    values.update({key: str(value) for key, value in aliases.items()})

    def replacement(match: re.Match[str]) -> str:
        key = match.group(1)
        value = values.get(key, "")
        if key == "Description":
            return value
        return html.escape(value, quote=False)

    result = SHORTCODE_PATTERN.sub(replacement, str(template))
    if not result.strip():
        raise ValueError(f"Description for ad {item['id']} is empty after shortcode substitution")
    if len(result) > 7500:
        raise ValueError(f"Description for ad {item['id']} exceeds 7500 characters")
    return result


def move_image(images: list[dict[str, str]], from_position: int, to_position: int) -> None:
    source = from_position - 1
    target = to_position - 1
    if source < 0 or source >= len(images) or target < 0 or target >= len(images):
        return
    image = images.pop(source)
    images.insert(target, image)


def resolved_source_images(urls: list[str], config: dict[str, object]) -> list[dict[str, object]]:
    """Keep source identity while serving explicitly configured, optimized copies."""
    overrides = config.get("source_image_overrides", {})
    result = []
    for index, original in enumerate(urls, start=1):
        url = original
        filename = overrides.get(original)
        if filename:
            asset = (ASSETS_DIR / filename).resolve()
            if not asset.is_relative_to(ASSETS_DIR.resolve()) or not asset.is_file():
                raise ValueError(f"Missing or invalid optimized source image: {filename}")
            relative = asset.relative_to(ASSETS_DIR.resolve()).as_posix()
            url = f"{MEDIA_PUBLIC_ROOT}/projects/{PROJECT_SLUG}/assets/{relative}"
        result.append({"id": source_image_id(original), "url": url, "position": index})
    return result


def output_images(
    item: dict[str, object], image_config: dict[str, object], public_base: str
) -> list[dict[str, str]]:
    version = str(item.get("card_version") or "").strip()
    generated_url = f"{public_base}/{item['id']}.png"
    if version:
        generated_url = f"{public_base}/{item['id']}/{version}.png"
    images = [{
        "id": "brand-card",
        "url": generated_url,
        "kind": "generated",
    }]
    source_items = item.get("source_image_items")
    if source_items is None:
        source_items = resolved_source_images(item["source_images"], {})
    images.extend({
        "id": image["id"],
        "url": image["url"],
        "kind": "source",
    } for image in source_items)
    override = image_config.get("lot_overrides", {}).get(str(item["id"]), {})
    for added in override.get("added", []):
        images.append({"id": str(added["id"]), "url": canonical_media_url(added["url"]), "kind": "added"})
    hidden = {str(value) for value in override.get("hidden", [])}
    images = [image for image in images if image["id"] not in hidden]
    natural_ids = [image["id"] for image in images]
    ordered_ids = [str(image_id) for image_id in override.get("order", []) if str(image_id) in natural_ids]
    has_individual_order = bool(ordered_ids) and ordered_ids != natural_ids
    for rule in image_config.get("bulk_rules", []):
        if rule.get("enabled") and rule_matches(item, rule):
            if rule.get("action") == "add":
                existing_ids = {str(image["id"]) for image in images}
                additions = [
                    {"id": str(image["id"]), "url": canonical_media_url(image["url"]), "kind": "bulk-added"}
                    for image in rule.get("images", [])
                    if str(image.get("id") or "") not in existing_ids
                    and str(image.get("id") or "") not in hidden
                ]
                mode = str(rule.get("position_mode") or "end")
                if mode == "start":
                    insert_at = 0
                elif mode == "position":
                    insert_at = max(0, min(len(images), int(rule.get("position") or 1) - 1))
                else:
                    insert_at = len(images)
                if len(images) + len(additions) > 40:
                    raise ValueError(f"Bulk image rule {rule.get('id')} creates more than 40 images for ad {item['id']}")
                images[insert_at:insert_at] = additions
            elif rule.get("action") == "hide":
                hidden_by_rule = {str(image_id) for image_id in rule.get("image_ids", [])}
                images = [image for image in images if str(image["id"]) not in hidden_by_rule]
            else:
                move_image(images, int(rule.get("from_position", 0)), int(rule.get("to_position", 0)))
    if has_individual_order:
        order = {image_id: index for index, image_id in enumerate(ordered_ids)}
        original = {image["id"]: index for index, image in enumerate(images)}
        images.sort(key=lambda image: (order.get(image["id"], len(order) + original[image["id"]])))
    return images


def housing_group(values: dict[str, str], urls: list[str]) -> dict:
    """Identify a repeatable source group, never by flat number, area or floor."""
    def norm(value):
        return " ".join(value.casefold().replace("ё", "е").split())

    markers = {}
    for kind, tags in {
        "section": ("Section", "SectionNumber", "SectionName"),
        "entrance": ("Entrance", "EntranceNumber"),
        "building": ("BuildingNumber", "Building", "BuildingName", "Corpus", "Korpus", "Block", "Housing", "Liter"),
        "stage": ("Stage", "ConstructionStage", "Phase"),
    }.items():
        for tag in tags:
            if values.get(tag):
                marker = re.sub(r"^(?:корпус|секция|подъезд|этап|литер|дом)\s*№?\s*", "", norm(values[tag]))
                if marker:
                    markers.setdefault(kind, set()).add(marker)

    address = norm(values.get("Address", ""))
    plans = set()
    for url in urls:
        path = unquote(urlparse(url).path)
        plan = re.search(r"/section_floor/([^/_]+)_\d+/([^/]+)$", path)
        if plan:
            plans.add((urlparse(url).hostname or "") + "/" + plan[1])
            for number in re.findall(r"_(\d+)_сек(?:ция)?(?=[_.]|$)", plan[2], re.I):
                markers.setdefault("section", set()).add(number)
    for kind, pattern in {
        "section": r"секц(?:ия)?",
        "entrance": r"подъезд",
        "building": r"(?:корп(?:ус)?|лит(?:ер|ера)?|строение)",
        "stage": r"(?:этап|очередь)",
    }.items():
        for number in re.findall(r"\b" + pattern + r"\b[.\s№-]*(\d+(?:[.,]\d+)?[а-яa-z]?)\b", address):
            markers.setdefault(kind, set()).add(number)
    if len(plans) > 1 or any(len(options) > 1 for options in markers.values()):
        return {"conflict": True}
    signals = {kind: next(iter(options)) for kind, options in markers.items()}
    if plans:
        signals["plan"] = next(iter(plans))
    location = [norm(values.get(k, "")) for k in ("Region", "City", "Address", "CompanyName", "Developer")]
    identity = [location, values.get("NewDevelopmentId", ""), signals]
    key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    return {"key": key, **signals}


def avito_section(urls: list[str], house_id: str, config: dict) -> dict:
    """Match original floor plans before image rules. Never infer from flat numbers."""
    mapping = config.get("avito_sections")
    if not mapping or house_id not in ("", mapping["development_id"]):
        return {}
    matches = {}
    for url in urls:
        parsed = urlparse(url)
        path = unquote(parsed.path)
        if parsed.hostname != mapping["host"] or "/section_floor/" not in path:
            continue
        plan = re.fullmatch(r"/media/section_floor/([^/_]+)_\d+/([^/]+)", path)
        entry = mapping["plans"].get(plan[1]) if plan else None
        if not entry or set(re.findall(r"_(\d+)_сек(?:ция)?(?=[_.]|$)", plan[2], re.I)) != {entry["section"]}:
            return {}
        matches[plan[1]] = entry
    return next(iter(matches.values())) if len(matches) == 1 else {}


def previous_prices() -> dict:
    root = os.environ.get("PUBLISHED_DATA_DIR") or os.environ.get("PUBLISHED_INVENTORY_ROOT")
    if not root:
        return {}
    path = Path(root) / "projects" / PROJECT_SLUG / "inventory.json"
    if not path.is_file():
        return {}
    records = json.loads(path.read_text(encoding="utf-8")).get("items", [])
    return {str(row["id"]): (row.get("price_watch", {}), row.get("feed_parameters", {}).get("Price"),
                             row.get("source_values", {}).get("Price")) for row in records}


def price_watch(item, settings, previous):
    """Keep the original source price across refreshes, including future bulk matches."""
    lot = str(item["id"])
    current = item.get("source_values", {}).get("Price")
    history, previous_override, previous_source = previous.get(lot, ({}, None, None))
    result = {}

    def record(key, holder, amount):
        token = f"{key}:{amount}"
        baseline = holder.get("price_baselines", {}).get(lot) or history.get(token)
        if not baseline and not history and previous_override == amount:
            baseline = previous_source
        if baseline or current:
            result[token] = baseline or current

    for rule in settings.get("bulk_rules", []):
        amount = rule.get("values", {}).get("Price")
        if amount and rule.get("enabled") and rule_matches(item, rule):
            record("rule-" + rule["id"], rule, amount)
    amount = settings.get("lot_values", {}).get(lot, {}).get("Price")
    if amount:
        record("lot", settings, amount)
    return result


def output_parameters(item: dict[str, object], parameter_config: dict[str, object]) -> dict[str, object]:
    values: dict[str, object] = {}
    if item.get("avito_section"):
        values["NewDevelopmentId"] = item["avito_section"]["housing_id"]
    group_key = item.get("housing_group", {}).get("key")
    confirmed = parameter_config.get("housing_map", {}).get(group_key)
    if confirmed and (not item.get("house_id") or item["house_id"] == confirmed["development_id"]):
        values["NewDevelopmentId"] = confirmed["housing_id"]
    for rule in parameter_config.get("bulk_rules", []):
        if rule.get("enabled") and rule_matches(item, rule):
            values.update(rule.get("values", {}))
    values.update(parameter_config.get("lot_values", {}).get(str(item["id"]), {}))
    floor = str(item.get("floor", "")).strip()
    if "Floors" in values and floor.isdecimal() and int(values["Floors"]) < int(floor):
        raise ValueError(f'Лот {item["id"]}: этажность дома меньше этажа квартиры ({floor})')
    if "Description" in values:
        values["Description"] = render_description(values["Description"], item, values)
    return values


def set_parameter(ad: ET.Element, tag: str, value: object) -> None:
    node = ad.find(tag)
    if node is None:
        node = ET.SubElement(ad, tag)
    else:
        node.clear()
    if isinstance(value, list):
        for option in value:
            child = ET.SubElement(node, "Option")
            child.text = str(option)
    else:
        node.text = str(value)


def sort_key(item: dict[str, object]) -> tuple[object, ...]:
    rooms = str(item["rooms"] or 0).strip()
    # Keep the original label in XML, filters and cards. Only sort studios as zero.
    if rooms.casefold() == "студия":
        rooms = "0"
    room_key = (0, int(rooms)) if rooms.isdecimal() else (1, rooms.casefold())
    return (
        str(item["house_id"]),
        room_key,
        float(str(item["area"] or 0)),
        int(str(item["floor"] or 0)),
        str(item["id"]),
    )


def write_feed(
    source_root: ET.Element,
    ads_by_id: dict[str, ET.Element],
    items: list[dict[str, object]],
    destination: Path,
) -> None:
    output_root = ET.Element(source_root.tag, source_root.attrib)
    for item in items:
        ad_id = str(item["id"])
        clone = copy.deepcopy(ads_by_id[ad_id])
        images = clone.find("Images")
        if images is None:
            images = ET.SubElement(clone, "Images")
        else:
            images.clear()
        for image in item["feed_images"]:
            ET.SubElement(images, "Image", {"url": str(image["url"])})
        for tag, value in item.get("feed_parameters", {}).items():
            set_parameter(clone, str(tag), value)
        output_root.append(clone)
    ET.indent(output_root, space="  ")
    ET.ElementTree(output_root).write(destination, encoding="utf-8", xml_declaration=True)


def main() -> None:
    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    rules_config = json.loads(RULES_PATH.read_text(encoding="utf-8"))
    rules = list(rules_config.get("rules", []))
    image_config = rules_config.get("image_settings", {})
    parameter_config = rules_config.get("parameter_settings", {})
    tree = ET.parse(INPUT_XML)
    root = tree.getroot()
    ads = [
        ad for ad in root.findall("Ad")
        if len(ad) or ad.attrib or (ad.text or "").strip()
    ]
    selective_render = os.environ.get("RENDER_IDS", "").strip().lower() not in ("", "all")

    items: list[dict[str, object]] = []
    ads_by_id: dict[str, ET.Element] = {}
    for ad in ads:
        ad_id = node_text(ad, "Id")
        if not ad_id:
            raise ValueError("Source feed contains an ad without Id")
        if ad_id in ads_by_id:
            raise ValueError(f"Duplicate ad Id in source feed: {ad_id}")
        urls = image_urls(ad)
        if not urls:
            raise ValueError(f"Ad {ad_id} has no images")
        plan_url = urls[0]
        values = source_values(ad)
        plan_file = f"cache/plans/{local_plan_name(plan_url)}"
        plan_path = WORK_DIR / plan_file
        if (
            os.environ.get("FAST_BUILD") != "1"
            and not selective_render
            and (not plan_path.exists() or plan_path.stat().st_size == 0)
        ):
            download(plan_url, plan_path)
        house_id = node_text(ad, "NewDevelopmentId")
        square = node_text(ad, "Square")
        item: dict[str, object] = {
            "id": ad_id,
            "house_id": house_id,
            "house": config["houses"].get(house_id, f"Дом {house_id}"),
            "rooms": node_text(ad, "Rooms"),
            "area": square,
            "floor": node_text(ad, "Floor"),
            "floors": node_text(ad, "Floors"),
            "price": node_text(ad, "Price"),
            "decoration": node_text(ad, "Decoration") or "Без отделки",
            "plan_url": plan_url,
            "plan_id": plan_id(square),
            "plan_file": plan_file,
            "output_file": f"images/{ad_id}.png",
            "source_images": urls,
            "avito_section": avito_section(urls, house_id, config),
            "housing_group": housing_group(values, urls),
            "source_tags": sorted(child.tag for child in ad if child.tag != "Images"),
            "source_values": values,
            "source_description": values.get("Description", values.get("description", "")),
        }
        items.append(item)
        ads_by_id[ad_id] = ad

    items.sort(key=sort_key)
    excluded_lot_ids = {str(value) for value in rules_config.get("excluded_lot_ids", [])}
    for item in items:
        item["excluded_from_feed"] = str(item["id"]) in excluded_lot_ids
    feed_items = [item for item in items if not item["excluded_from_feed"]]
    representatives: dict[str, dict[str, object]] = {}
    for item in feed_items:
        representatives.setdefault(str(item["plan_id"]), item)
    pilot_items = sorted((copy.deepcopy(item) for item in representatives.values()), key=sort_key)
    checked_at = datetime.now(timezone(timedelta(hours=3))).isoformat(timespec="seconds")
    today = checked_at[:10]
    public_base = canonical_media_url(config["public_image_base_url"]).rstrip("/")
    current_renderer_digest = renderer_digest(config)

    def decorate_item(item: dict[str, object]) -> None:
        item["promotion"] = active_promotion(item, rules, today)
        item["source_image_items"] = resolved_source_images(item["source_images"], config)
        item["feed_parameters"] = output_parameters(item, parameter_config)
        item["floors"] = item["feed_parameters"].get("Floors", item["floors"])
        item["price"] = item["feed_parameters"].get("Price", item["price"])
        item["decoration"] = item["feed_parameters"].get("Decoration", item["decoration"])
        item["card_version"] = card_version(item, current_renderer_digest)
        item["feed_images"] = output_images(item, image_config, public_base)

    price_settings = {
        "bulk_rules": [r for r in parameter_config.get("bulk_rules", []) if r.get("values", {}).get("Price")],
        "lot_values": {k: v for k, v in parameter_config.get("lot_values", {}).items() if v.get("Price")},
        "price_baselines": parameter_config.get("price_baselines", {}),
    }
    watching = price_settings["bulk_rules"] or price_settings["lot_values"]
    previous = previous_prices() if watching else {}
    for item in items:
        if watching:
            item["price_watch"] = price_watch(item, price_settings, previous)
        decorate_item(item)
    promotions_by_id = {str(item["id"]): item.get("promotion") for item in items}
    for item in pilot_items:
        decorate_item(item)
        item["promotion"] = promotions_by_id[str(item["id"])]

    source_tag_counts: dict[str, int] = {}
    for item in items:
        for tag in item["source_tags"]:
            source_tag_counts[tag] = source_tag_counts.get(tag, 0) + 1

    shared = {
        "project": config["project"],
        "source": "Profitbase XML from GitHub Actions secret",
        "checked_at": checked_at,
        "source_ads": len(ads),
        "unique_plans": len(pilot_items),
        "publish_ready": False,
        "publish_blocker": "Demonstration feed only. Do not connect to Avito until explicit approval.",
        "promotion_rules": rules_config,
        "source_tag_counts": source_tag_counts,
    }
    full_manifest = {
        **shared,
        "full_ads": len(feed_items),
        "excluded_ads": len(items) - len(feed_items),
        "items": items,
    }
    pilot_manifest = {**shared, "pilot_ads": len(pilot_items), "items": pilot_items}
    FULL_MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    FULL_MANIFEST_PATH.write_text(json.dumps(full_manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    PILOT_MANIFEST_PATH.write_text(json.dumps(pilot_manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    write_feed(root, ads_by_id, feed_items, FULL_XML_PATH)
    write_feed(root, ads_by_id, pilot_items, PILOT_XML_PATH)
    print(json.dumps({
        "source_ads": len(ads),
        "full_ads": len(feed_items),
        "excluded_ads": len(items) - len(feed_items),
        "pilot_ads": len(pilot_items),
        "unique_plans": len(pilot_items),
        "full_xml": str(FULL_XML_PATH),
        "pilot_xml": str(PILOT_XML_PATH),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
