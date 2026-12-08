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

FIELDS = ("ID", "URL", "Image", "Title", "Description", "Price", "Currency")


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


def generate(xml: bytes, template: str, project_name: str, allow_empty: bool = False) -> tuple[bytes, int]:
    template = validate_template(template)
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
        if not lot_id or lot_id in seen:
            raise ValueError(f"ID {lot_id}: отсутствует или повторяется ID")
        seen.add(lot_id)
        try:
            url = page_url(template, {"id": lot_id, "house_id": text("NewDevelopmentId"), "apartment_number": text("ApartmentNumber")})
            images = [image.get("url") or (image.text or "").strip() for image in ad.findall("Images/Image")]
            image = next((value for value in images if urlsplit(value).scheme in {"http", "https"} and urlsplit(value).hostname), "")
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
        rows.append((lot_id, url, image, title, plain_text(text("Description")), price, "RUB" if price else ""))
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
                args += ["--if-match", if_match]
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
        if source[1] == pointer.get("source_etag") and store.head(pointer["csv_key"]):
            return {"project": project, "state": "unchanged"}
        try:
            csv_body, offers = generate(source[0], pointer["url_template"], project_name, allow_empty=True)
        except (ValueError, ET.ParseError) as error:
            message = str(error)
            store.write(f"yandex-feeds/{project}/error.json", json.dumps({"manual_revision": pointer.get("manual_revision"), "source_etag": source[1], "message": message, "attempted_at": datetime.now(timezone.utc).isoformat()}, ensure_ascii=False).encode(), "application/json; charset=utf-8")
            return {"project": project, "state": "validation_error", "message": message}
        revision = str(uuid.uuid4())
        csv_key = f"yandex-feeds/{project}/files/{revision}.csv"
        store.write(csv_key, csv_body, "text/csv; charset=utf-8")
        if store.head(source_key) != source[1]:
            store.delete(csv_key)
            continue
        updated = {**pointer, "revision": revision, "csv_key": csv_key, "previous_csv_key": pointer["csv_key"], "source_etag": source[1], "offers": offers, "generated_at": datetime.now(timezone.utc).isoformat()}
        if store.write(pointer_key, json.dumps(updated, ensure_ascii=False).encode(), "application/json; charset=utf-8", if_match=record[1]):
            return {"project": project, "state": "updated", "offers": offers}
        store.delete(csv_key)
    raise RuntimeError(f"Yandex feed changed repeatedly during update: {project}; retry required")
