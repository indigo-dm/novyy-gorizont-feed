"""Cian XML 2.0 for Orion. Use only published lots and approved images."""
import json
import re
import xml.etree.ElementTree as ET
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

from realty_storage import refresh_xml
from yandex_feed import plain_text

ROOT = 'cian-feeds/orion/'


def fields(parent, **values):
    for name, value in values.items():
        if value:
            ET.SubElement(parent, name).text = value


def generate(xml, settings, mapping=None, project="orion"):
    if b'<!DOCTYPE' in xml.upper():
        raise ValueError('Недопустимый DOCTYPE')
    source = ET.fromstring(xml)
    if source.tag != 'Ads' or any(ad.tag != 'Ad' for ad in source):
        raise ValueError('Некорректный XML объекта')
    rows = mapping['lots'] if mapping is not None else json.loads(Path(__file__).with_name('orion-cian.json').read_text(encoding='utf-8'))['lots']
    root = ET.Element('feed')
    fields(root, feed_version='2')
    seen = set()
    for ad in source:
        f = {n.tag:(n.text or '').strip() for n in ad if not len(n)}
        lot = f.get('Id','')
        row = rows.get(lot)
        if not row or row['number'] != f.get('ApartmentNumber') or row['id'] in seen:
            raise ValueError(f'Проверьте соответствие ID Циан для лота {lot}')
        seen.add(row['id'])
        section = settings['sections'][row['section']]
        rooms = f.get('Rooms','')
        if rooms in ('0','Студия'):
            rooms = '9'
        elif rooms == 'Свободная планировка':
            rooms = '7'
        elif re.fullmatch('[1-9][0-9]*',rooms):
            rooms = str(min(int(rooms),6))
        else:
            raise ValueError(f'Лот {lot}: проверьте комнатность')
        square = f.get('Square','').replace(',','.')
        living = (f.get('LivingSpace') or row['living']).replace(',','.')
        kitchen = (f.get('KitchenSpace') or row['kitchen']).replace(',','.')
        if (not square or any(v and (not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?', v) or Decimal(v)<=0)
                              for v in (square,living,kitchen))
                or Decimal(living or '0')+Decimal(kitchen or '0') >= Decimal(square)
                or any(not re.fullmatch('[1-9][0-9]*',f.get(k,'')) for k in ('Floor','Floors','Price'))
                or int(f['Floor']) > int(f['Floors'])):
            raise ValueError(f'Лот {lot}: проверьте площади, этаж и цену')
        description = plain_text(f.get('Description',''))
        if not 15 <= len(description) <= 3000:
            raise ValueError(f'Лот {lot}: описание должно содержать от 15 до 3000 символов')
        options = [(n.text or '').strip() for n in ad.findall('BalconyOrLoggiaMulti/Option')]

        def outdoor(kind, value):
            if not options:
                return value
            return (value or '1') if kind in options else ''

        images = {}
        for node in ad.findall('Images/Image'):
            url = node.get('url') or (node.text or '').strip()
            parts = urlsplit(url)
            if parts.scheme not in ('http','https') or not parts.hostname:
                continue
            if settings['cards'] != 'include' and parts.path.startswith(f'/media/projects/{project}/images/'):
                continue
            images[url] = None
        plan = row['plan'] if row['plan'] in images else ''
        images.pop(plan,None)
        photos = list(images)[:49 if plan else 50]
        if not plan and not photos:
            raise ValueError(f'Лот {lot}: нет доступных изображений')
        obj = ET.SubElement(root,'object')
        fields(obj, Category='newBuildingFlatSale', ExternalId=row['id'], Description=description,
               Address=settings['address'], FlatRoomsCount=rooms)
        fields(ET.SubElement(ET.SubElement(obj,'Phones'),'PhoneSchema'), CountryCode='+7', Number=settings['phone'][2:])
        fields(obj, TotalArea=square, FloorNumber=f['Floor'])
        jk = ET.SubElement(obj,'JKSchema')
        fields(jk, Id=settings['complex'], Name=settings['name'])
        house = ET.SubElement(jk,'House')
        fields(house, Id=section['house'], Name=row['section'])
        fields(ET.SubElement(house,'Flat'), FlatNumber=row['number'])
        fields(obj, LivingArea=living, KitchenArea=kitchen, LoggiasCount=outdoor('Лоджия', row['loggias']))
        first = bool(plan) and (settings['planFirst'] or not photos)
        if plan:
            fields(ET.SubElement(obj,'LayoutPhoto'), FullUrl=plan, IsDefault=str(first).lower())
        if photos:
            gallery = ET.SubElement(obj,'Photos')
            for i, url in enumerate(photos):
                fields(ET.SubElement(gallery,'PhotoSchema'), FullUrl=url, IsDefault=str(not first and i==0).lower())
        fields(obj, BalconiesCount=outdoor('Балкон', row['balconies']))
        fields(ET.SubElement(obj,'Building'), Name=row['section'], FloorsCount=f['Floors'])
        fields(ET.SubElement(obj,'BargainTerms'), Price=f['Price'], Currency='rur')
    return ET.tostring(root, encoding='utf-8', xml_declaration=True), len(seen)


def refresh_cian(store, project):
    return refresh_xml(store, project, ROOT.replace('/orion/', f'/{project}/'), generate, 'cian')
