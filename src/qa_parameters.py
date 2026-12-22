from __future__ import annotations

import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from apply_issue_settings import card_parameter_values, parameter_settings, parameter_value
from build_pilot import housing_group, output_parameters, price_watch, sort_key, write_feed
from parameter_catalog import PARAMETER_CATALOG


lots = [dict(house_id="1", rooms=r, area="25.1", floor="2", id=str(i))
        for i, r in enumerate(["10", "Студия", "2", "1", "Другое"])]
assert [lot["rooms"] for lot in sorted(lots, key=sort_key)] == ["Студия", "1", "2", "10", "Другое"]
assert sort_key(dict(lots[1], rooms=" СТУДИЯ ")) == sort_key(dict(lots[1], rooms="0"))


def test_housing_mapping():
    addr = {"City": "Азов", "Address": "Ленина, 279", "Section": "Секция 2"}
    group = housing_group(addr, [])
    assert group["section"] == "2"
    assert housing_group(dict(addr, Floor="9", Id="123", ApartmentNumber="1"), []) == group
    assert housing_group(dict(addr, Section="3"), []) != group
    assert housing_group(dict(addr, City="Другой"), []) != group
    assert housing_group(dict(addr, SectionNumber="1"), []) == {"conflict": True}
    assert housing_group({"Address": "ул. Пушкина, корпус 3, секция 4"}, [])["building"] == "3"
    assert housing_group({"Address": "ул. Пушкина, корпус 3, секция 4"}, [])["section"] == "4"
    assert housing_group(addr, ["https://example.org/section_floor/a_2/a_1_сек.jpg"]) == {"conflict": True}
    lot = {"id": "42", "area": "38", "house_id": "", "housing_group": group}
    assert not output_parameters(lot, {})
    entry = {"development_id": "9543007", "housing_id": "15152417"}
    settings = parameter_settings({"housing_map": {group["key"]: entry}}, set())
    assert output_parameters(dict(lot, id="43"), settings)["NewDevelopmentId"] == "15152417"
    assert not output_parameters(dict(lot, house_id="123"), settings)
    assert not output_parameters(dict(lot, housing_group={"conflict": True}), settings)
    assert output_parameters(dict(lot, house_id="9543007"), settings)["NewDevelopmentId"] == "15152417"
    settings["bulk_rules"] = [{"enabled": True, "values": {"NewDevelopmentId": "123"}}]
    assert output_parameters(lot, settings)["NewDevelopmentId"] == "123"
    settings["lot_values"]["42"] = {"NewDevelopmentId": "456"}
    assert output_parameters(lot, settings)["NewDevelopmentId"] == "456"
    for bad in ([], {"bad": entry}, {group["key"]: dict(entry, housing_id="bad")}):
        try:
            parameter_settings({"housing_map": bad}, set())
        except ValueError:
            continue
        raise AssertionError("Invalid housing map accepted")


test_housing_mapping()

floor_lot = dict(lots[0], floor="9", source_values={"Floors": "12"})
assert parameter_value("Floors", " 19 ", "Floors") == "19"
for bad in ("", "0", "-1", "2.5", "1 9", "19 этажей"):
    try:
        parameter_value("Floors", bad, "Floors")
    except ValueError:
        continue
    raise AssertionError(bad)
assert card_parameter_values(floor_lot, {})[2] == "12"
floor_settings = {"bulk_rules": [{"enabled": True, "values": {"Floors": "19"}}]}
assert card_parameter_values(floor_lot, floor_settings)[2] == "19"
assert output_parameters(dict(floor_lot, source_values={}), floor_settings)["Floors"] == "19"
floor_settings["lot_values"] = {"0": {"Floors": "20", "Description": "{{Floors}} / {{floors}}"}}
assert card_parameter_values(floor_lot, floor_settings)[2] == "20"
assert output_parameters(floor_lot, floor_settings)["Description"] == "20 / 20"
try:
    output_parameters(floor_lot, {"lot_values": {"0": {"Floors": "8"}}})
except ValueError:
    pass
else:
    raise AssertionError("Floors < Floor")

price_lot = {"id": "51", "area": "40", "source_values": {"Price": "5000000"}}
price_settings = {"bulk_rules": [{"enabled": True, "values": {"Price": "4200000"}}]}
assert parameter_value("Price", "4 200 000", "Price") == "4200000"
for bad_price in ("", "0", "-1", "0.5", "1e10", "нет"):
    try:
        parameter_value("Price", bad_price, "Price")
    except ValueError:
        continue
    raise AssertionError("Invalid price accepted")
assert card_parameter_values(price_lot, {})[-1] == "5000000"
assert card_parameter_values(price_lot, price_settings)[-1] == "4200000"
price_settings["lot_values"] = {"51": {"Price": "4100000", "Description": "{{Price}} / {{price}}"}}
assert card_parameter_values(price_lot, price_settings)[-1] == "4100000"
assert output_parameters(price_lot, price_settings)["Description"] == "4100000 / 4100000"
# A rule can cover lots which were absent when the manager created it.
watch_settings = parameter_settings({
    "lot_values": {"51": {"Price": "4100000"}},
    "price_baselines": {"51": "4500000"},
    "bulk_rules": [{"id": "test", "enabled": True, "values": {"Price": "4200000"},
                    "price_baselines": {"51": "4400000"}}],
}, set())
assert price_watch(price_lot, watch_settings, {}) == {"lot:4100000": "4500000", "rule-test:4200000": "4400000"}
new_lot = dict(price_lot, id="52")
first = price_watch(new_lot, watch_settings, {})
assert first == {"rule-test:4200000": "5000000"}
new_lot["source_values"] = {"Price": "5500000"}
prior = {"52": (first, "4200000", "5000000")}
assert price_watch(new_lot, watch_settings, prior) == first
assert price_watch(new_lot, watch_settings, {"52": ({}, "4200000", "5000000")}) == first
assert price_watch(new_lot, {}, prior) == {}
watch_settings["bulk_rules"][0]["price_baselines"]["52"] = "5500000"
assert price_watch(new_lot, watch_settings, prior) == {"rule-test:4200000": "5500000"}
assert "price_baselines" not in parameter_settings({"price_baselines": {"51": "4500000"}}, set())
catalog = {item["tag"]: item for item in PARAMETER_CATALOG}

assert catalog["KitchenSpace"] == {
    "tag": "KitchenSpace",
    "name": "Площадь кухни",
    "kind": "number",
    "min": 2,
    "max": 100,
    "step": 0.01,
    "supported": True,
}
assert catalog["LivingSpace"]["min"] == 5
assert catalog["LivingSpace"]["max"] == 5000
assert catalog["RoomType"]["values"] == ["Изолированные", "Смежные"]
assert catalog["ContactMethod"]["default"] == "По телефону"
assert catalog["BalconyOrLoggiaMulti"]["values"] == ["Балкон", "Лоджия"]
assert catalog["VideoURL"]["kind"] == "url"
assert catalog["NDAdditionally"]["name"] == "Дополнительно о планировке"

assert parameter_value("KitchenSpace", "8,43", "KitchenSpace") == "8.43"
assert parameter_value("KitchenSpace", "100", "KitchenSpace") == "100"
assert parameter_value("LivingSpace", "42.66", "LivingSpace") == "42.66"
assert parameter_value("RoomType", ["Изолированные", "Смежные"], "RoomType") == ["Изолированные", "Смежные"]
assert parameter_value("ContactMethod", "По телефону", "ContactMethod") == "По телефону"
assert parameter_value("BalconyOrLoggiaMulti", ["Лоджия"], "BalconyOrLoggiaMulti") == ["Лоджия"]
assert parameter_value("VideoURL", "https://vkvideo.ru/video-123_456", "VideoURL") == "https://vkvideo.ru/video-123_456"
assert parameter_value("VideoURL", "https://rutube.ru/video/abcdef123456/", "VideoURL") == "https://rutube.ru/video/abcdef123456/"
shorts_url = "https://rutube.ru/shorts/6eb93920d73f3fda6d3c7c5a6c340db1/"
assert parameter_value("VideoURL", shorts_url, "VideoURL") == shorts_url

for tag, value in (("KitchenSpace", "1.99"), ("LivingSpace", "5000.01")):
    try:
        parameter_value(tag, value, tag)
    except ValueError:
        pass
    else:
        raise AssertionError(f"{tag} accepted an out-of-range value")

for value in ("https://example.com/video/123", "http://vkvideo.ru/video-123_456", "https://vkvideo.ru/clip123", "https://rutube.ru/channel/123", "https://rutube.ru/shorts/", "http://rutube.ru/shorts/123", "https://rutube.ru.example.com/shorts/123"):
    try:
        parameter_value("VideoURL", value, "VideoURL")
    except ValueError:
        pass
    else:
        raise AssertionError(f"VideoURL accepted an unsupported URL: {value}")

assert catalog["HouseType"]["values"] == ["Кирпичный", "Панельный", "Блочный", "Монолитный", "Монолитно-кирпичный"]
for house_type in catalog["HouseType"]["values"]:
    assert parameter_value("HouseType", house_type, "HouseType") == house_type
assert catalog["Decoration"]["values"] == ["Без отделки", "Предчистовая", "Чистовая"]
assert catalog["ContactPhone"]["kind"] == "text"
for tag, bad in [("HouseType", ""), ("HouseType", "Другой"), ("HouseType", ["Блочный"]), ("Decoration", "Другое"), ("ContactPhone", ""), ("ContactPhone", "телефон")]:
    try:
        parameter_value(tag, bad, tag)
    except ValueError:
        pass
    else:
        raise AssertionError(tag)

settings = parameter_settings({
    "bulk_rules": [{"id": "test", "include_ids": ["1", "2"], "values": {
        "HouseType": "Монолитно-кирпичный", "Decoration": "Предчистовая", "ContactPhone": "+7 (900) 000-00-01",
        "Description": "{{Decoration}} {{decoration}} {{ContactPhone}}",
    }}],
    "lot_values": {"2": {"HouseType": "Блочный", "Decoration": "Чистовая", "ContactPhone": "89000000002"}},
}, set())
source = ET.fromstring("<Ads>" + "".join(
    f"<Ad><Id>{i}</Id><ContactPhone>89000000000</ContactPhone><Decoration>Без отделки</Decoration></Ad>"
    for i in range(1, 4)) + "</Ads>")
for ad in list(source)[1:]:
    ET.SubElement(ad, "HouseType").text = "Панельный"
items = []
for i in ("1", "2", "3"):
    lot = dict(id=i, rooms="1", area="45", feed_images=[])
    lot["feed_parameters"] = output_parameters(lot, settings)
    items.append(lot)
assert card_parameter_values(items[0], settings) == ("1", "Предчистовая", "", "")
assert card_parameter_values(items[1], settings) == ("1", "Чистовая", "", "")
assert card_parameter_values(items[2], settings) == card_parameter_values(items[2], {})
with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp) / "avito.xml"
    write_feed(source, {a.findtext("Id"): a for a in source}, items, path)
    ads = ET.parse(path).findall("Ad")
    assert [a.findtext("ContactPhone") for a in ads] == ["+7 (900) 000-00-01", "89000000002", "89000000000"]
    assert [a.findtext("HouseType") for a in ads] == ["Монолитно-кирпичный", "Блочный", "Панельный"]
    assert [a.findtext("Decoration") for a in ads] == ["Предчистовая", "Чистовая", "Без отделки"]
    assert ads[1].findtext("Description") == "Чистовая Чистовая 89000000002"
    assert all(len(a.findall(tag)) == 1 for a in ads for tag in ("ContactPhone", "Decoration", "HouseType"))

print({"parameter_catalog": True, "parameter_validation": True})
