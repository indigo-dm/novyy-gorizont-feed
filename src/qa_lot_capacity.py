"""Exercise large selections through settings validation and outgoing XML."""
import copy
import json
import tempfile
from pathlib import Path
import xml.etree.ElementTree as ET

from apply_issue_settings import validate
from build_pilot import active_promotion, output_images, output_parameters, write_feed
from project_context import CONFIG_PATH, PROJECT_DIR, PROJECT_SLUG

config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
for count in (250, 251, 1000):
    ids = [str(991000000 + index) for index in range(count)]
    scope = {"include_ids": ids, "exclude_ids": []}
    payload = {
        "version": 4,
        "rules": [{"id": "capacity", "enabled": True, "text": "Test", **scope}],
        "excluded_lot_ids": ids,
        "parameter_settings": {
            "lot_values": {lot: {"Description": f"Individual {lot}"} for lot in ids},
            "bulk_rules": [{"id": "description", "values": {"Description": "Selected {{Id}}"}, **scope}],
        },
        "image_settings": {
            "lot_overrides": {lot: {"hidden": ["src-hidden"]} for lot in ids},
            "bulk_rules": [{"id": "hide", "action": "hide", "image_ids": ["src-hidden"], **scope}],
        },
    }
    clean = validate(payload, set(config["houses"]), PROJECT_SLUG, PROJECT_DIR, config)
    assert len(clean["excluded_lot_ids"]) == count
    assert len(clean["image_settings"]["lot_overrides"]) == count
    assert len(clean["parameter_settings"]["lot_values"]) == count
    for section in ("parameter_settings", "image_settings"):
        assert clean[section]["bulk_rules"][0]["include_ids"] == ids
    assert clean["rules"][0]["include_ids"] == ids
    # Exclusion scopes must also accept the entire selection, retaining ID checks.
    exclusions = copy.deepcopy(payload)
    for rule in (exclusions["rules"][0], exclusions["parameter_settings"]["bulk_rules"][0], exclusions["image_settings"]["bulk_rules"][0]):
        rule.update(include_ids=[], exclude_ids=ids)
    validate(exclusions, set(config["houses"]), PROJECT_SLUG, PROJECT_DIR, config)
    root = ET.Element("Ads")
    items = []
    for lot in ids:
        ad = ET.SubElement(root, "Ad")
        ET.SubElement(ad, "Id").text = lot
        item = {"id": lot, "house_id": "", "rooms": "1", "floor": "3", "area": "42", "plan_id": "test", "source_values": {}, "source_images": []}
        assert active_promotion(item, clean["rules"], "2026-12-06")
        item["feed_parameters"] = output_parameters(item, clean["parameter_settings"])
        item["feed_images"] = output_images(item, clean["image_settings"], "https://example.com/images")
        items.append(item)
    with tempfile.TemporaryDirectory() as temporary:
        destination = Path(temporary) / "avito.xml"
        write_feed(root, {ad.findtext("Id"): ad for ad in root}, items, destination)
        ads = ET.parse(destination).getroot().findall("Ad")
        assert len(ads) == count
        assert all(ad.findtext("Description") == f"Individual {ad.findtext('Id')}" for ad in ads)
    print({"lots": count, "validated_and_exported": True})

for mutate in (
    lambda p: p.update(excluded_lot_ids=["invalid"]),
    lambda p: p["rules"][0].update(include_ids=["invalid"]),
    lambda p: p["parameter_settings"]["bulk_rules"][0].update(exclude_ids=["invalid"]),
    lambda p: p["image_settings"].update(lot_overrides={"invalid": {}}),
    lambda p: p["parameter_settings"].update(lot_values={"invalid": {}}),
):
    invalid = copy.deepcopy(payload)
    mutate(invalid)
    try:
        validate(invalid, set(config["houses"]), PROJECT_SLUG, PROJECT_DIR, config)
    except ValueError:
        pass
    else:
        raise AssertionError("Malformed lot ID accepted")
print({"malformed_ids_rejected": True})
