"""Domclick new-build XML. Unit IDs are never derived from another platform."""
import re
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit
from platform_mapping import seed, compatible, text, area, dom_registry, dom_unit
from realty_storage import refresh_xml
from yandex_feed import plain_text


def media_url(url):
    return re.sub(r'^https?://indigo-feed-studio-gateway\.pages\.dev(?=/media/)',
                  'https://feed-api.indigo-dm.ru', url, flags=re.I)


def add(node, **fields):
    for name,value in fields.items():
        if value:
            ET.SubElement(node,name).text=value


def generate(xml, s, mapping=None, project='orion', trial=False):
    if b'<!DOCTYPE' in xml.upper():
        raise ValueError('Недопустимый источник Домклика')
    ads=ET.fromstring(xml)
    if ads.tag!='Ads' or any(n.tag!='Ad' for n in ads):
        raise ValueError('Некорректный XML объекта')
    rows=(mapping or seed(project,'domclick'))['lots']
    root=ET.Element('complexes')
    jk=ET.SubElement(root,'complex')
    add(jk,id=s['complex'],name=s['name'],latitude=s['latitude'],longitude=s['longitude'],address=s['address'])
    registry=dom_registry(s,project)
    groups={}
    seen=set()
    units=set()
    photos=None
    for ad in ads:
        lot=text(ad,'Id')
        r=rows.get(lot)
        if not r or not compatible(r,ad) or r['id'] in seen:
            raise ValueError('Проверьте соответствие квартиры '+lot)
        seen.add(r['id'])
        name='Орион' if project=='orion' else r['section']
        sec=s['sections'][name]
        unit=dom_unit(registry,s,r,ad)
        if not trial and (not sec['house'] or not unit):
            raise ValueError('Не указан ID корпуса или помещения '+r['number'])
        if unit:
            if unit in units or not re.fullmatch(r'[\w./-]{1,100}',unit):
                raise ValueError('Проверьте ID помещения '+r['number'])
            units.add(unit)
        f={n.tag:(n.text or '').strip() for n in ad if not len(n)}
        room='0' if f.get('Rooms')=='Студия' else f.get('Rooms','')
        size=f.get('Square','').replace(',','.')
        if (room not in ('0','1','2','3','4','5') or not area(size)
                or not all(re.fullmatch('[1-9][0-9]*',f.get(k,'')) for k in ('Price','Floor','Floors'))
                or int(f['Price'])<1500000 or int(f['Floor'])>int(f['Floors'])):
            raise ValueError('Проверьте цену, площадь, комнатность и этаж квартиры '+r['number'])
        plan_url=media_url(r['plan'])
        gallery=list(dict.fromkeys(media_url(n.get('url') or (n.text or '').strip()) for n in ad.findall('Images/Image')))
        gallery=[v for v in gallery if urlsplit(v).scheme in ('http','https') and urlsplit(v).hostname]
        cards=[v for v in gallery if urlsplit(v).path.startswith(f'/media/projects/{project}/images/')]
        plans=[u for u in gallery if u==plan_url or s['cards']=='include' and u in cards]
        if s['planFirst'] and plan_url in plans:
            plans.sort(key=lambda u:u!=plan_url)
        if not plans:
            raise ValueError('Нет опубликованной планировки квартиры '+r['number'])
        common=[u for u in gallery if u not in cards and u!=plan_url]
        photos=common if photos is None else [u for u in photos if u in common]
        group=groups.setdefault(sec['house'] or 'section:'+name,dict(name=name,section=sec,
            floors='20' if project=='orion' else f['Floors'],flats={}))
        if name!=group['name']:
            group['name']=s['name']
        group['floors']=str(max(int(group['floors']),int(f['Floors'])))
        if any(group['section'][k]!=sec[k] for k in ('stage','year','quarter')):
            raise ValueError('Разные сроки или стадии у корпуса '+sec['house'])
        if r['number'] in group['flats']:
            raise ValueError('Проверьте этажность и номера квартир в '+name)
        flat=ET.Element('flat')
        group['flats'][r['number']]=flat
        add(flat,flat_id=r['id'],apartment=r['number'],domrf_id=unit,floor=f['Floor'],room=room)
        images=ET.SubElement(flat,'plans')
        for u in plans:
            add(images,plan=u)
        renovation=f.get('Decoration','').lower()
        living=(f.get('LivingSpace') or r.get('living','')).replace(',','.')
        kitchen=(f.get('KitchenSpace') or r.get('kitchen','')).replace(',','.')
        add(flat,description=plain_text(f.get('Description','')),
            renovation=renovation if renovation in ('без отделки','черновая','предчистовая','чистовая') else '',
            price=f['Price'],area=size,living_area=living if area(living) else '',
            kitchen_area=kitchen if area(kitchen) else '',housing_type='0')
    if photos:
        images=ET.SubElement(jk,'images')
        for u in photos:
            add(images,image=u)
    buildings=ET.SubElement(jk,'buildings') if groups else None
    for group in groups.values():
        name,section=group['name'],group['section']
        house=section['house']
        building=ET.SubElement(buildings,'building')
        add(building,id=house,name=name,floors=group['floors'],building_state=section['stage'],
            built_year=section['year'],ready_quarter=section['quarter'])
        ET.SubElement(building,'flats').extend(group['flats'].values())
    if s['phone']:
        add(ET.SubElement(jk,'sales_info'),sales_phone=s['phone'])
    add(ET.SubElement(jk,'developer'),id=s['developer'],name=s['company'],phone=s['developerPhone'],site=s['site'])
    body=ET.tostring(root, encoding='utf-8',xml_declaration=True)
    if len(body)>10_000_000:
        raise ValueError('XML Домклика больше 10 МБ')
    return body,len(seen)


def refresh_domclick(store, project):
    return refresh_xml(store,project,f'domclick-feeds/{project}/',generate,'domclick', export_version='vps-media-1')
