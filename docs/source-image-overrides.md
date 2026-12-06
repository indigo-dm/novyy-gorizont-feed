# Optimized source images

An optional `source_image_overrides` map in each project's `config.json` maps an exact source URL to a file relative to that project's `assets/` directory. Only that project is affected. Missing files and paths outside `assets/` block the build.

The original source XML and `source_images` used for identity remain unchanged. The outgoing full/pilot XML and public inventory use the replacement URL, retaining the ID derived from the original URL. Existing order and exclusion rules therefore continue to apply. Full site builds copy assets; fast builds explicitly copy configured replacements before publication. `publish_project_assets.py --dry-run` lists these files without uploading them.

## Truda 12/3, prepared 2026-12-06

- Source: https://pb12296.profitbase.ru/uploads/building_image/12296/6810cc156decd.png
- Original: 23,355,346 bytes, RGBA PNG, 4097 × 3606.
- Original SHA256: `a5b8c5c39b1e06553b5ea1792237b73948884386d87e21cc2a54c4b2c5f8997b`.
- Replacement: `assets/optimized/profitbase-6810cc156decd-50c5c44cf834.png`.
- Replacement: 2,204,220 bytes, RGBA PNG, 1200 × 1056; alpha retained. Resizing changes image pixels; this is not a lossless reduction of the original resolution.
- Replacement SHA256: `50c5c44cf8341343dddab0d46af24d9da622a4dacd9e76eeaf093f48864f5451`.
- Generated using Sharp 0.35.5 / libvips 8.18.7: `sharp(input).resize({width:1200, withoutEnlargement:true}).png({compressionLevel:9, adaptiveFiltering:true}).toFile(output)`.
- Width 1200 was selected for this source render after the user's size correction. Existing branded output is 1200 × 900; frontend library uploads separately use a 2000 px maximum long side. This change does not establish a universal 1200 px upload limit.
- Read-only inspection of current feed references found 17 affected Truda lots and none in the other four projects.

The original remains on Profitbase. Local preparation does not publish the replacement; media and data must be published through the normal authorized deployment flow.

Checks: `python src/qa_source_images.py` exercises source identity, order, exclusions, unchanged original XML, outgoing full/pilot XML, inventory and the fast publication tree. `python src/qa_lot_capacity.py` checks 250/251/1000-lot settings and export separately.
