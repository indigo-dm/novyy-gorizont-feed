"""Check optimized source URLs without changing identity, order or source XML."""
import json
import tempfile
import os
import runpy
import struct
from pathlib import Path
from unittest.mock import patch
import xml.etree.ElementTree as ET

import build_pilot as builder
import project_context
from project_context import ROOT

project = ROOT / "projects" / "truda-12-3"
config = json.loads((project / "config.json").read_text(encoding="utf-8"))
original, filename = next(iter(config["source_image_overrides"].items()))
optimized = (project / "assets" / filename).read_bytes()
assert optimized[:8] == b"\x89PNG\r\n\x1a\n"
assert struct.unpack(">II", optimized[16:24]) == (1200, 1056)
assert optimized[25] == 6  # RGBA; preserve transparency.
assert len(optimized) < 2500 * 1024
with patch.object(builder, "ASSETS_DIR", project / "assets"), patch.object(builder, "PROJECT_SLUG", "truda-12-3"):
    source = builder.resolved_source_images(["https://example.com/plan.jpg", original], config)
    expected = f"{builder.MEDIA_PUBLIC_ROOT}/projects/truda-12-3/assets/{filename}"
    assert source[1]["url"] == expected
    assert source[1]["id"] == builder.source_image_id(original)
    assert builder.resolved_source_images([original], {})[0]["url"] == original
    for invalid in ("../config.json", "missing.png"):
        try:
            builder.resolved_source_images([original], {"source_image_overrides": {original: invalid}})
        except ValueError:
            pass
        else:
            raise AssertionError("Invalid asset accepted")

item = {"id": "1", "source_images": [entry["url"] for entry in source], "source_image_items": source}
images = builder.output_images(item, {}, "https://example.com/images")
assert images[-1]["url"] == expected
override = {"lot_overrides": {"1": {"order": [source[1]["id"], "brand-card", source[0]["id"]]}}}
assert builder.output_images(item, override, "https://example.com/images")[0]["url"] == expected
override["lot_overrides"]["1"]["hidden"] = [source[1]["id"]]
assert expected not in [image["url"] for image in builder.output_images(item, override, "https://example.com/images")]
root = ET.fromstring(f'<Ads><Ad><Id>1</Id><Images><Image url="{original}" /></Images></Ad></Ads>')
before = ET.tostring(root)
item["feed_images"] = images
with tempfile.TemporaryDirectory() as temporary:
    for name in ("avito.xml", "pilot-avito.xml"):
        destination = Path(temporary) / name
        builder.write_feed(root, {"1": root[0]}, [item], destination)
        assert ET.parse(destination).find("Ad/Images")[-1].get("url") == expected
assert ET.tostring(root) == before
print({"optimized_url": expected, "identity_order_hidden_source_preserved": True, "full_and_pilot_xml": True})

# Exercise the real builder and fast publication tree on an isolated source feed.
with tempfile.TemporaryDirectory() as temporary:
    work = Path(temporary)
    output = work / "output"
    source_path = work / "source.xml"
    rules_path = work / "rules.json"
    rules_path.write_text('{"rules": []}', encoding="utf-8")
    source_root = ET.Element("Ads")
    for index in range(17):
        ad = ET.SubElement(source_root, "Ad")
        for tag, value in {"Id": str(index + 1), "NewDevelopmentId": "11849962", "Rooms": "1", "Square": "42", "Floor": "3", "Floors": "12", "Price": "10000000"}.items():
            ET.SubElement(ad, tag).text = value
        images = ET.SubElement(ad, "Images")
        for url in ("https://example.com/plan.jpg", original):
            ET.SubElement(images, "Image", {"url": url})
    ET.ElementTree(source_root).write(source_path)
    source_bytes = source_path.read_bytes()
    with patch.dict(os.environ, {"FAST_BUILD": "1", "FAST_SITE_DIR": str(work / "site")}):
        with patch.multiple(builder, CONFIG_PATH=project / "config.json", RULES_PATH=rules_path, ASSETS_DIR=project / "assets", PROJECT_SLUG="truda-12-3", INPUT_XML=source_path, OUTPUT_DIR=output, FULL_MANIFEST_PATH=output / "full-manifest.json", PILOT_MANIFEST_PATH=output / "pilot-manifest.json", FULL_XML_PATH=output / "avito.xml", PILOT_XML_PATH=output / "pilot-avito.xml", WORK_DIR=work):
            builder.main()
        input_dir = work / "input"
        input_dir.mkdir()
        (input_dir / "avito.xml").write_bytes(source_bytes)
        with patch.multiple(project_context, CONFIG_PATH=project / "config.json", RULES_PATH=rules_path, ASSETS_DIR=project / "assets", PROJECT_SLUG="truda-12-3", INPUT_DIR=input_dir, OUTPUT_DIR=output):
            runpy.run_path(str(ROOT / "src" / "build_fast_data.py"), run_name="__main__")
    site = work / "site" / "projects" / "truda-12-3"
    inventory = json.loads((site / "inventory.json").read_text(encoding="utf-8"))
    assert len(inventory["items"]) == 17
    assert all(item["source_images"][-1]["url"] == expected and item["feed_images"][-1]["url"] == expected for item in inventory["items"])
    assert (site / "assets" / filename).read_bytes() == (project / "assets" / filename).read_bytes()
    assert (site / "source-profitbase.xml").read_bytes() == source_bytes
    for name in ("avito.xml", "pilot-avito.xml"):
        assert all(ad.find("Images")[-1].get("url") == expected for ad in ET.parse(site / name).getroot())
print({"real_fast_build": True, "inventory_lots": 17, "optimized_asset_in_publication_tree": True})
