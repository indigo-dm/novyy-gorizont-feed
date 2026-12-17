"""Atomic replacement of manually enabled XML exports."""
import json
from platform_mapping import compatible, dom_registry, dom_unit
import re
import uuid
from datetime import datetime, timezone
import xml.etree.ElementTree as ET

SOURCE = 'published/projects/orion/avito.xml'
JSON = 'application/json; charset=utf-8'


def refresh_xml(store, project, root, generate, channel, *, export_version=None):
    pointer = root + "current.json"
    source = f'published/projects/{project}/avito.xml'
    map_key = f'platform-maps/{project}.json'
    for _ in range(4):
        record = store.read(pointer)
        if not record:
            return {'state':'not_configured' if project=='orion' or store.head(map_key) else 'unsupported'}
        ptr = json.loads(record[0])
        if ptr.get('project') != project or not re.fullmatch(root + r'files/[a-f0-9-]{36}\.xml', ptr['xml_key']):
            raise ValueError('Invalid Realty pointer')
        saved = store.read(map_key)
        version = saved[1] if saved else ''
        mapping = json.loads(saved[0]).get('maps',{}).get(channel) if saved else None
        # Rebuild previously enabled exports once when their format changes.
        if ((export_version is None or ptr.get('export_version') == export_version)
                and store.head(source) == ptr['source_etag'] and version == ptr.get('mapping_etag','')
                and store.head(ptr['xml_key'])):
            return {'state':'unchanged'}
        xml, etag = store.read(source)
        try:
            skipped = []
            settings = ptr['settings']
            if not mapping and project!='orion':
                raise ValueError('Таблица соответствий ещё не создана.')
            if mapping:
                if b'<!DOCTYPE' in xml.upper():
                    raise ValueError('Invalid XML')
                ads = ET.fromstring(xml)
                if ads.tag!='Ads' or any(n.tag!='Ad' for n in ads):
                    raise ValueError('Invalid source')
                sections = dict(settings['sections'])
                for name,house in mapping['sections'].items():
                    if name in sections:
                        continue
                    if channel=='cian':
                        sections[name] = {'house':house}
                    else:
                        dates = mapping.get('dates',{}).get(name,{})
                        if re.fullmatch(r'(?:19|20|21)\d\d|2200',dates.get('year','')) and dates.get('quarter') in ('1','2','3','4'):
                            sections[name] = dict(dates,house=house,stage='')
                settings = dict(settings,sections=sections)
                registry = dom_registry(settings,project) if channel=='domclick' else {}
                for ad in list(ads):
                    lot = (ad.findtext('Id') or '').strip()
                    row = mapping['lots'].get(lot)
                    if channel=='domclick' and row and not compatible(row,ad):
                        raise ValueError('Изменились характеристики квартиры '+lot+'. Проверьте соответствие.')
                    section = 'Орион' if channel=='domclick' and project=='orion' else (row or {}).get('section')
                    if (not row or not compatible(row,ad) or section not in sections or
                            channel=='domclick' and (not sections[section].get('house') or
                            not dom_unit(registry,settings,row,ad))):
                        skipped.append(lot)
                        ads.remove(ad)
                if skipped and not len(ads):
                    raise ValueError('Нет подтверждённых соответствий. Проверьте источник и секции.')
                xml = ET.tostring(ads, encoding='utf-8')
            body, offers = generate(xml, settings,mapping,project)
        except (ValueError, KeyError, ET.ParseError) as error:
            if store.head(source) != etag or store.head(pointer) != record[1]:
                continue
            store.write(root+'error.json', json.dumps({'revision':ptr['revision'], 'source_etag':etag,
                        'message':str(error)}).encode(), JSON)
            return {'state':'validation_error', 'message':str(error)}
        revision = str(uuid.uuid4())
        key = root + 'files/' + revision + '.xml'
        store.write(key, body, 'application/xml; charset=utf-8')
        updated = {**ptr, 'revision':revision, 'source_etag':etag, 'xml_key':key, 'mapping_etag':version, 'skipped':skipped,
                   'previous_xml_key':ptr['xml_key'], 'offers':offers, 'generated_at':datetime.now(timezone.utc).isoformat()}
        if export_version is not None:
            updated['export_version'] = export_version
        if store.head(source) == etag and (store.head(map_key) or "") == version and store.write(pointer, json.dumps(updated).encode(), JSON, if_match=record[1]):
            return {'state':'updated', 'offers':offers}
        store.delete(key)
    raise RuntimeError('Realty feed changed repeatedly during update')
