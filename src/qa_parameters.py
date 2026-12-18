from __future__ import annotations

from apply_issue_settings import parameter_value
from build_pilot import sort_key
from parameter_catalog import PARAMETER_CATALOG


lots = [dict(house_id="1", rooms=r, area="25.1", floor="2", id=str(i))
        for i, r in enumerate(["10", "Студия", "2", "1", "Другое"])]
assert [lot["rooms"] for lot in sorted(lots, key=sort_key)] == ["Студия", "1", "2", "10", "Другое"]
assert sort_key(dict(lots[1], rooms=" СТУДИЯ ")) == sort_key(dict(lots[1], rooms="0"))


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

print({"parameter_catalog": True, "parameter_validation": True})
