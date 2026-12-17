"""Regenerate the opt-in Orion Realty feed from the published Avito snapshot."""
import json
import re
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from yandex_feed import plain_text

ROOT = 'realty-feeds/orion/'
POINTER = ROOT + 'current.json'
SOURCE = 'published/projects/orion/avito.xml'
NS = 'http://webmaster.yandex.ru/schemas/feed/realty/2010-06'
JSON = 'application/json; charset=utf-8'


def fields(parent, values):
    for name, value in values.items():
        if value:
            ET.SubElement(parent, name).text = value


def generate(xml, settings):
    mapping = json.loads(Path(__file__).with_name('orion-yrl.json').read_text(encoding='utf8'))
    if b'<!DOCTYPE' in xml.upper():
        raise ValueError('Недопустимый DOCTYPE')
    source = ET.fromstring(xml)
    if source.tag != 'Ads' or any(ad.tag != 'Ad' for ad in source):
        raise ValueError('Некорректный XML объекта')
    root = ET.Element('realty-feed', xmlns=NS)
    fields(root, {'generation-date': datetime.now(timezone.utc).isoformat(timespec='seconds')})
    seen = set()
    for ad in source:
        f = {node.tag: (node.text or '').strip() for node in ad if not len(node)}
        lot = f.get('Id', '')
        row = mapping['lots'].get(lot)
        if not row or row['number'] != f.get('ApartmentNumber') or row['id'] in seen:
            raise ValueError(f'Проверьте соответствие ID Авито и Яндекса для лота {lot}')
        seen.add(row['id'])
        section = settings['sections'].get(row['section'])
        if not section:
            raise ValueError('Уточните настройки секции ' + row['section'])
        studio = f.get('Rooms') == 'Студия'
        areas = {'area': f.get('Square', ''), 'living-space': f.get('LivingSpace') or row.get('living', ''),
                 'kitchen-space': f.get('KitchenSpace') or row.get('kitchen', '')}
        areas = {key: (value or '').replace(',', '.') for key, value in areas.items()}
        numbers = [f.get(key, '') for key in ('Price', 'Floor', 'Floors')] + [areas['area']]
        numbers.extend(v for v in areas.values() if v)
        if (any(not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?', v) or float(v) <= 0 for v in numbers)
                or not studio and not re.fullmatch('[1-9][0-9]*', f.get('Rooms', ''))):
            raise ValueError(f'Лот {lot}: проверьте цену, площади, этаж и комнатность')
        offer = ET.SubElement(root, 'offer', {'internal-id': row['id']})
        fields(offer, {'type':'продажа', 'creation-date':row['created'], 'property-type':'жилая',
                       'category':'квартира', 'deal-status':'продажа от застройщика'})
        fields(ET.SubElement(offer, 'location'), {'country':'Россия', 'locality-name':'Ростов-на-Дону',
                'region':'Ростовская область', 'district':'Советский район', 'address':settings['address']})
        fields(ET.SubElement(offer, 'price'), {'value':f['Price'], 'currency':'RUB'})
        fields(ET.SubElement(offer, 'sales-agent'), {'category':'developer', 'phone':settings['phone'],
                'organization':settings['company'], 'url':settings['website'], 'email':settings['mail']})
        for key, value in areas.items():
            if value:
                fields(ET.SubElement(offer, key), {'value':value, 'unit':'кв. м'})
        images = [i.get('url') or (i.text or '').strip() for i in ad.findall('Images/Image')]
        images = [url for url in images if urlsplit(url).scheme in ('http','https') and urlsplit(url).hostname]
        if settings['planFirst'] and row['plan'] in images:
            images.insert(0, images.pop(images.index(row['plan'])))
        for url in images:
            image = ET.SubElement(offer, 'image')
            image.text = url
            if url == row['plan']:
                image.set('tag','plan')
        if images:
            fields(offer, {'is-image-order-change-allowed':'false'})

        def options(tag):
            return [(v.text or '').strip().lower().replace('ё','е') for v in ad.findall(tag+'/Option')]

        def one(values, allowed):
            return values[0] if len(values) == 1 and values[0] in allowed else ''

        view = options('ViewFromWindows')
        lifts = [f.get(k, '') for k in ('PassengerElevator', 'CargoElevator')]
        fields(offer, {
            'renovation':one([f.get('Decoration','').lower()], ('без отделки','черновая','чистовая','предчистовая','под ключ')),
            'balcony':one(options('BalconyOrLoggiaMulti'), ('балкон','лоджия')),
            'bathroom-unit':one(options('BathroomMulti'), ('совмещенный','раздельный')),
            'window-view':'во двор и на улицу' if {'во двор','на улицу'}.issubset(view) else one(view, ('во двор','на улицу')),
            'lift':'1' if any(n.isdecimal() and int(n)>0 for n in lifts) else '0' if lifts == ['0','0'] else '',
            'description':plain_text(f.get('Description',''))[:10000], 'new-flat':'да',
            'studio':'1' if studio else '', 'rooms':'' if studio else f['Rooms'],
            'floor':f['Floor'], 'floors-total':f['Floors'], 'building-name':'Орион',
            'yandex-building-id':settings['complex'], 'yandex-house-id':section['house'],
            'building-section':row['section'], 'built-year':section['year'], 'ready-quarter':section['quarter'],
            'building-state':section['stage'], 'ceiling-height':f.get('CeilingHeight')})
    return ET.tostring(root, encoding='utf-8', xml_declaration=True), len(seen)


def refresh_realty(store, project):
    if project != 'orion':
        return {'state':'unsupported'}
    for _ in range(4):
        record = store.read(POINTER)
        if not record:
            return {'state':'not_configured'}
        ptr = json.loads(record[0])
        if ptr.get('project') != project or not re.fullmatch(ROOT + r'files/[a-f0-9-]{36}\.xml', ptr['xml_key']):
            raise ValueError('Invalid Realty pointer')
        if store.head(SOURCE) == ptr['source_etag'] and store.head(ptr['xml_key']):
            return {'state':'unchanged'}
        xml, etag = store.read(SOURCE)
        try:
            body, offers = generate(xml, ptr['settings'])
        except (ValueError, KeyError, ET.ParseError) as error:
            if store.head(SOURCE) != etag or store.head(POINTER) != record[1]:
                continue
            store.write(ROOT+'error.json', json.dumps({'revision':ptr['revision'], 'source_etag':etag,
                        'message':str(error)}).encode(), JSON)
            return {'state':'validation_error', 'message':str(error)}
        revision = str(uuid.uuid4())
        key = ROOT + 'files/' + revision + '.xml'
        store.write(key, body, 'application/xml; charset=utf-8')
        updated = {**ptr, 'revision':revision, 'source_etag':etag, 'xml_key':key,
                   'previous_xml_key':ptr['xml_key'], 'offers':offers, 'generated_at':datetime.now(timezone.utc).isoformat()}
        if store.head(SOURCE) == etag and store.write(POINTER, json.dumps(updated).encode(), JSON, if_match=record[1]):
            return {'state':'updated', 'offers':offers}
        store.delete(key)
    raise RuntimeError('Realty feed changed repeatedly during update')
