import csv
import hashlib
import io
import json
import uuid
from yandex_feed import generate, refresh_project


class Store:
    def __init__(self):
        self.objects = {}
        self.before_commit = None
        self.after_csv = None

    def read(self, key):
        body = self.objects.get(key)
        return (body, '"' + hashlib.sha256(body).hexdigest() + '"') if body is not None else None

    def head(self, key):
        value = self.read(key)
        return value[1] if value else None

    def write(self, key, body, content_type, if_match=None):
        if if_match and self.before_commit:
            callback, self.before_commit = self.before_commit, None
            callback()
        if if_match is not None and self.head(key) != if_match:
            return False
        self.objects[key] = body
        if key.endswith(".csv") and self.after_csv:
            callback, self.after_csv = self.after_csv, None
            callback()
        return True

    def delete(self, key):
        self.objects.pop(key, None)


project = "orion"
pointer_key = f"published/projects/{project}/yandex-feed.json"
source_key = f"published/projects/{project}/avito.xml"


def xml(price="12500000.50", ids=("00123", "456")):
    return ('<Ads>' + ''.join(f'<Ad><Id>{lot}</Id><Price>{price}</Price><Rooms>2</Rooms><Floor>12</Floor><Square>42.22</Square><NewDevelopmentId>77</NewDevelopmentId><ApartmentNumber>12/3</ApartmentNumber><Description>&lt;p&gt;Текст, "кавычки" &amp;amp; символы&lt;/p&gt;&lt;p&gt;Новая строка&lt;/p&gt;</Description><Images><Image url="https://example.test/branded.png"/></Images></Ad>' for lot in ids) + '</Ads>').encode()


store = Store()
store.objects[source_key] = xml()
assert refresh_project(store, project, "ЖК Тест")["state"] == "not_configured"
assert pointer_key not in store.objects and len(store.objects) == 1


def manual(template):
    previous = json.loads(store.objects[pointer_key]) if pointer_key in store.objects else {}
    revision = str(uuid.uuid4())
    csv_key = f"yandex-feeds/{project}/files/{revision}.csv"
    csv_body, offers = generate(store.objects[source_key], template, "ЖК Тест")
    store.objects[csv_key] = csv_body
    pointer = {"version": 1, "project": project, "revision": revision, "manual_revision": revision, "url_template": template, "csv_key": csv_key, "previous_csv_key": previous.get("csv_key", ""), "source_etag": store.head(source_key), "offers": offers, "manual_at": "2026-12-08T10:00:00Z"}
    store.objects[pointer_key] = json.dumps(pointer).encode()
    return pointer


first = manual("https://first.example/flats/{id}?house={house_id}&number={apartment_number}")
store.objects[source_key] = xml("13000000.50", ids=("00123",))
assert refresh_project(store, project, "ЖК Тест")["state"] == "updated"
pointer = json.loads(store.objects[pointer_key])
assert pointer["manual_revision"] == first["manual_revision"] and pointer["manual_at"] == first["manual_at"]
rows = list(csv.DictReader(io.StringIO(store.objects[pointer["csv_key"]].decode())))
assert len(rows) == 1 and rows[0]["ID"] == "00123" and rows[0]["Price"] == "13000000.50"
assert rows[0]["URL"] == "https://first.example/flats/00123?house=77&number=12%2F3"
assert rows[0]["Description"] == 'Текст, "кавычки" & символы\nНовая строка\n\n2-комнатная квартира, 42,22 м², 12 этаж'
assert rows[0]["Image"] == "https://example.test/branded.png"
assert (rows[0]["custom_label_0"], rows[0]["custom_label_1"], rows[0]["custom_label_2"]) == ("Комнат: 2", "Этаж: 12", "Площадь: 42,22 м²")
assert all(value in rows[0]["Title"] for value in ("2-комнатная квартира", "42,22 м²", "12 этаж"))
count = len(store.objects)
assert refresh_project(store, project, "ЖК Тест")["state"] == "unchanged" and len(store.objects) == count

second = manual("https://second.example/")
store.objects[source_key] = xml("14000000", ids=("00123",))
refresh_project(store, project, "ЖК Тест")
pointer = json.loads(store.objects[pointer_key])
assert pointer["url_template"] == second["url_template"]
assert b"https://second.example/" in store.objects[pointer["csv_key"]]

# A manual URL change during an old automatic job must win, including the next update.
store.objects[source_key] = xml("15000000", ids=("00123",))
store.before_commit = lambda: manual("https://latest.example/{id}")
refresh_project(store, project, "ЖК Тест")
pointer = json.loads(store.objects[pointer_key])
assert pointer["url_template"] == "https://latest.example/{id}"
assert b"https://latest.example/00123" in store.objects[pointer["csv_key"]]
store.objects[source_key] = xml("16000000", ids=("00123",))
store.after_csv = lambda: store.objects.update({source_key: xml("17000000", ids=("00123",))})
refresh_project(store, project, "ЖК Тест")
pointer = json.loads(store.objects[pointer_key])
assert b"17000000" in store.objects[pointer["csv_key"]]
assert pointer["source_etag"] == store.head(source_key)

# Invalid new data retain the complete previous CSV and last successful settings.
previous_pointer = store.objects[pointer_key]
previous_csv = store.objects[pointer["csv_key"]]
store.objects[source_key] = xml("NaN", ids=("00123",))
assert refresh_project(store, project, "ЖК Тест")["state"] == "validation_error"
assert store.objects[pointer_key] == previous_pointer and store.objects[pointer["csv_key"]] == previous_csv
error = json.loads(store.objects[f"yandex-feeds/{project}/error.json"])
assert error["manual_revision"] == pointer["manual_revision"]

# An intentionally empty outgoing feed must remove old offers from our CSV.
store.objects[source_key] = b"<Ads/>"
assert refresh_project(store, project, "ЖК Тест")["state"] == "updated"
pointer = json.loads(store.objects[pointer_key])
assert pointer["offers"] == 0
assert list(csv.DictReader(io.StringIO(store.objects[pointer["csv_key"]].decode()))) == []
assert refresh_project(store, "teatral", "Другой объект")["state"] == "not_configured"
print({"ok": True, "manual_first_only": True, "auto_updates_final_data": True, "latest_manual_url_wins": True, "concurrent_source_change": True, "unchanged_data_reused": True, "invalid_update_retains_last_good": True, "empty_feed_removes_old_offers": True, "project_isolation": True})
