"""Regenerate configured Yandex CSV exports after publishing outgoing feed data."""
from __future__ import annotations

import csv
import io
import json
import re
import subprocess
import tempfile
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit
import xml.etree.ElementTree as ET

FIELDS = ("ID", "URL", "Image", "Title", "Description", "Price", "Currency", "custom_label_0", "custom_label_1", "custom_label_2")


def with_details(value, details, separator):
    normalized = lambda text: re.sub(r"\s", "", text.lower().replace(",", "."))
    existing = normalized(value)
    missing = [detail for detail in details if detail and not re.search(r"(?<![0-9])" + re.escape(normalized(detail)), existing)]
    return value + (separator if value and missing else "") + ", ".join(missing)


def normalize_settings(value=None):
    value = value if value is not None else {}
    if not isinstance(value, dict):
        raise ValueError('Некорректные условия Яндекса')
    conditions, ids, images = value.get('conditions', []), value.get('include_ids', []), value.get('images', {})
    if not isinstance(conditions, list) or not isinstance(ids, list) or not isinstance(images, dict):
        raise ValueError('Некорректные условия Яндекса')
    clean = []
    for rule in conditions:
        if not isinstance(rule, dict) or not isinstance(rule.get('field'), str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}', rule['field']) or rule.get('op') not in {'eq','neq','contains','gte','lte','in'} or not isinstance(rule.get('value'), str) or not rule['value'].strip():
            raise ValueError('Заполните все условия отбора')
        entry = {key: rule[key].strip() for key in ('field','op','value')}
        if entry['op'] in {'gte','lte'} and not re.fullmatch(r'-?\d+(?:[.,]\d+)?', entry['value']):
            raise ValueError('Для сравнения укажите число')
        clean.append(entry)
    if any(not isinstance(lot, str) or not lot for lot in ids):
        raise ValueError('Некорректный выбор квартир')
    clean_images = {}
    for lot, ref in images.items():
        if not lot or not isinstance(ref, dict) or not isinstance(ref.get('id'), str) or not isinstance(ref.get('url'), str) or not re.match(r'^https?://', ref['url']):
            raise ValueError('Некорректный выбор изображения')
        clean_images[lot] = {'id':ref['id'], 'url':ref['url']}
    result = {'conditions':clean, 'include_ids':list(dict.fromkeys(ids)), 'images':clean_images}
    if len(json.dumps(result, ensure_ascii=False, separators=(',', ':')).encode('utf-8')) > 1024 * 1024:
        raise ValueError('Настройки Яндекса превышают 1 МБ')
    return result


def needs_inventory(settings):
    return any(rule['field'] in {'plan_id','house_id'} for rule in settings['conditions']) or any(ref['id'] for ref in settings['images'].values())


def matches(fields, lot, settings):
    if settings['include_ids'] and lot not in settings['include_ids']:
        return False
    for rule in settings['conditions']:
        actual, expected, op = str(fields.get(rule['field'], '')).strip(), rule['value'], rule['op']
        if op == 'eq' and actual != expected or op == 'neq' and actual == expected or op == 'contains' and expected.lower() not in actual.lower() or op == 'in' and actual not in [v.strip() for v in expected.split(';')]:
            return False
        if op in {'gte','lte'}:
            if not re.fullmatch(r'-?\d+(?:[.,]\d+)?', actual):
                return False
            left, right = Decimal(actual.replace(',','.')), Decimal(expected.replace(',','.'))
            if op == 'gte' and left < right or op == 'lte' and left > right:
                return False
    return True


def validate_template(value: str) -> str:
    template = value.strip()
    if not template or len(template) > 2048 or any(character.isspace() for character in template):
        raise ValueError("Укажите URL страницы предложения")
    tokens = re.findall(r"\{([^{}]*)\}", template)
    if set(tokens) - {"id", "house_id", "apartment_number"} or re.search(r"[{}]", re.sub(r"\{[^{}]*\}", "", template)):
        raise ValueError("Неподдерживаемая переменная в URL")
    parsed = urlsplit(re.sub(r"\{[^{}]*\}", "1", template))
    parsed.port
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or "{" in template.split("://", 1)[1].split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]:
        raise ValueError("Некорректный HTTP(S) URL")
    return template


def page_url(template: str, values: dict[str, str]) -> str:
    for token in re.findall(r"\{([^{}]+)\}", template):
        if not values[token]:
            raise ValueError("Нет значения для {" + token + "}")
    value = re.sub(r"\{([^{}]+)\}", lambda match: quote(values[match[1]], safe="~()*!.'-"), template)
    parsed = urlsplit(value)
    host = parsed.hostname.encode("idna").decode("ascii").lower()
    host = f"[{host}]" if ":" in host else host
    if parsed.port and not (parsed.scheme == "https" and parsed.port == 443 or parsed.scheme == "http" and parsed.port == 80):
        host += f":{parsed.port}"
    safe = "/:@-._~!$&'()*+,;=%?"
    return urlunsplit((parsed.scheme, host, quote(parsed.path or "/", safe=safe), quote(parsed.query, safe=safe), quote(parsed.fragment, safe=safe)))


class PlainText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in {"script", "style"}:
            self.hidden += 1
        if tag == "br" and not self.hidden:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"}:
            self.hidden = max(0, self.hidden - 1)
        if tag in {"p", "div", "li"} and not self.hidden:
            self.parts.append("\n")

    def handle_data(self, value: str) -> None:
        if not self.hidden:
            self.parts.append(value)


def plain_text(value: str) -> str:
    parser = PlainText()
    parser.feed(value)
    parser.close()
    return "\n".join(line for line in (" ".join(line.split()) for line in "".join(parser.parts).splitlines()) if line)


def generate(xml: bytes, template: str, project_name: str, allow_empty: bool = False, settings=None, inventory=None) -> tuple[bytes, int]:
    template = validate_template(template)
    settings = normalize_settings(settings)
    if needs_inventory(settings) and inventory is None:
        raise ValueError('Для условий или изображений нужен опубликованный каталог квартир')
    items = {str(item['id']):item for item in (inventory or {}).get('items', [])}
    if b"<!DOCTYPE" in xml.upper():
        raise ValueError("Неподдерживаемый DOCTYPE")
    root = ET.fromstring(xml)
    if root.tag != "Ads":
        raise ValueError("Некорректный исходящий XML")
    rows = []
    seen = set()
    for ad in root.findall("Ad"):
        text = lambda tag: (ad.findtext(tag) or "").strip()
        lot_id = text("Id")
        item = items.get(lot_id, {})
        fields = {node.tag:(node.text or '').strip() for node in ad if len(node) == 0}
        fields.update({key:str(item.get(key, '')) for key in ('plan_id','house_id')})
        if not matches(fields, lot_id, settings):
            continue
        if not lot_id or lot_id in seen:
            raise ValueError(f"ID {lot_id}: отсутствует или повторяется ID")
        seen.add(lot_id)
        try:
            url = page_url(template, {"id": lot_id, "house_id": text("NewDevelopmentId"), "apartment_number": text("ApartmentNumber")})
            images = [image.get("url") or (image.text or "").strip() for image in ad.findall("Images/Image")]
            image = next((value for value in images if urlsplit(value).scheme in {"http", "https"} and urlsplit(value).hostname), "")
            ref = settings['images'].get(lot_id)
            if ref:
                selected = next((entry['url'] for entry in item.get('feed_images', []) if str(entry.get('id', '')) == ref['id']), '') if ref['id'] else ref['url']
                if selected not in images or not selected:
                    raise ValueError('Выбранное изображение больше не входит в опубликованную галерею. Выберите другое.')
                image = selected
            if not image:
                raise ValueError("Нет ссылки на изображение")
            price = text("Price")
            if price and (not re.fullmatch(r"\d+(?:\.\d+)?", price) or not Decimal(price).is_finite() or Decimal(price) <= 0):
                raise ValueError("Некорректная цена")
        except (ValueError, InvalidOperation) as error:
            raise ValueError(f"ID {lot_id}: {error}") from error
        rooms = text("Rooms")
        title = "Квартира-студия" if rooms in {"0", "Студия"} else f"{rooms}-комнатная квартира" if rooms else "Квартира"
        area = text("Square").replace(".", ",")
        title = text("Title") or title + (f", {area} м²" if area else "") + f" — {project_name}"
        floor = text("Floor")
        room_name = "Квартира-студия" if rooms in {"0", "Студия"} else f"{rooms}-комнатная квартира" if rooms else ""
        details = [room_name, f"{area} м²" if area else "", f"{floor} этаж" if floor else ""]
        rows.append((lot_id, url, image, with_details(title, details, " · "), with_details(plain_text(text("Description")), details, "\n\n"), price, "RUB" if price else "", f"Комнат: {rooms}" if rooms else "", f"Этаж: {floor}" if floor else "", f"Площадь: {area} м²" if area else ""))
    if not rows and not allow_empty:
        raise ValueError("В опубликованном фиде нет предложений")
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(FIELDS)
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8"), len(rows)


class S3Store:
    def __init__(self, aws: str, endpoint: str, bucket: str, env: dict[str, str]):
        self.base = [aws, "s3api"]
        self.options = ["--bucket", bucket, "--endpoint-url", endpoint, "--output", "json", "--no-cli-pager"]
        self.env = env

    def call(self, operation: str, args: list[str], missing_ok: bool = False, conflict_ok: bool = False):
        result = subprocess.run(self.base + [operation] + self.options + args, env=self.env, capture_output=True, text=True)
        if result.returncode:
            if missing_ok and re.search(r"NoSuchKey|NotFound|\(404\)", result.stderr):
                return None
            if conflict_ok and re.search(r"PreconditionFailed|ConditionalRequestConflict|\(412\)|\(409\)", result.stderr):
                return None
            raise RuntimeError(f"R2 {operation} failed: {result.stderr[:500]}")
        return json.loads(result.stdout or "{}")

    def read(self, key: str):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "object"
            metadata = self.call("get-object", ["--key", key, str(path)], missing_ok=True)
            return (path.read_bytes(), metadata["ETag"]) if metadata is not None else None

    def head(self, key: str):
        result = self.call("head-object", ["--key", key], missing_ok=True)
        return result["ETag"] if result is not None else None

    def write(self, key: str, body: bytes, content_type: str, if_match: str | None = None):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "object"
            path.write_bytes(body)
            args = ["--key", key, "--body", str(path), "--content-type", content_type, "--cache-control", "no-store"]
            if if_match is not None:
                args += ["--if-none-match" if if_match == "*" else "--if-match", if_match]
            return self.call("put-object", args, conflict_ok=if_match is not None) is not None

    def delete(self, key: str):
        self.call("delete-object", ["--key", key])


def refresh_project(store, project: str, project_name: str) -> dict[str, object]:
    pointer_key = f"published/projects/{project}/yandex-feed.json"
    source_key = f"published/projects/{project}/avito.xml"
    for attempt in range(5):
        record = store.read(pointer_key)
        if record is None:
            return {"project": project, "state": "not_configured"}
        pointer = json.loads(record[0])
        if pointer.get("version") != 1 or pointer.get("project") != project or not re.fullmatch(rf"yandex-feeds/{re.escape(project)}/files/[a-f0-9-]{{36}}\.csv", pointer.get("csv_key", "")):
            raise ValueError("Invalid Yandex feed pointer")
        source = store.read(source_key)
        if source is None:
            raise RuntimeError(f"Published source is missing: {project}")
        settings = normalize_settings(pointer.get('settings'))
        inventory_key = f'published/projects/{project}/inventory.json'
        inventory_record = store.read(inventory_key) if needs_inventory(settings) else None
        inventory_etag = inventory_record[1] if inventory_record else ''
        if needs_inventory(settings) and not inventory_record:
            raise RuntimeError(f'Published inventory is missing: {project}')
        if source[1] == pointer.get("source_etag") and inventory_etag == pointer.get('inventory_etag', '') and store.head(pointer["csv_key"]):
            return {"project": project, "state": "unchanged"}
        try:
            inventory = json.loads(inventory_record[0]) if inventory_record else None
            csv_body, offers = generate(source[0], pointer["url_template"], project_name, allow_empty=True, settings=settings, inventory=inventory)
        except (ValueError, ET.ParseError) as error:
            message = str(error)
            store.write(f"yandex-feeds/{project}/error.json", json.dumps({"manual_revision": pointer.get("manual_revision"), "source_etag": source[1], "message": message, "attempted_at": datetime.now(timezone.utc).isoformat()}, ensure_ascii=False).encode(), "application/json; charset=utf-8")
            return {"project": project, "state": "validation_error", "message": message}
        revision = str(uuid.uuid4())
        csv_key = f"yandex-feeds/{project}/files/{revision}.csv"
        store.write(csv_key, csv_body, "text/csv; charset=utf-8")
        if store.head(source_key) != source[1] or inventory_record and store.head(inventory_key) != inventory_etag:
            store.delete(csv_key)
            continue
        updated = {**pointer, "revision": revision, "csv_key": csv_key, "previous_csv_key": pointer["csv_key"], "source_etag": source[1], "inventory_etag":inventory_etag, "offers": offers, "generated_at": datetime.now(timezone.utc).isoformat()}
        if store.write(pointer_key, json.dumps(updated, ensure_ascii=False).encode(), "application/json; charset=utf-8", if_match=record[1]):
            return {"project": project, "state": "updated", "offers": offers}
        store.delete(csv_key)
    raise RuntimeError(f"Yandex feed changed repeatedly during update: {project}; retry required")
