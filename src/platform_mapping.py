"""Per-project, append-only joins for Azbuka feeds. No prices or galleries imported."""
import json
import re
from collections import defaultdict, Counter
from decimal import Decimal
from pathlib import Path
from urllib.request import build_opener, HTTPRedirectHandler
import xml.etree.ElementTree as ET

ORION = 'https://maximum.abc-dev.ru/feed/complex/40/'
FILES = {'cian':'cian.xml', 'yrl':'yandex.xml', 'domclick':'domclick.xml'}
MAX = 32 * 1024 * 1024
BASE = re.compile(r'https://[a-z0-9-]+\.abc-dev\.ru/feed/complex/[1-9][0-9]*/')


class Direct(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def download(url):
    with build_opener(Direct()).open(url, timeout=12) as response:
        return response.read(MAX+1)


def parse(data):
    if len(data)>MAX or b'<!DOCTYPE' in data.upper() or b'\x00' in data:
        raise ValueError('Invalid XML')
    root = ET.fromstring(data)
    for n in root.iter():
        n.tag = n.tag.split('}')[-1]
    return root


def text(node, path):
    return (node.findtext(path) or '').strip()


def area(s):
    s = s.replace(',', '.')
    return Decimal(s) if re.fullmatch(r'\d{1,6}(?:\.\d+)?',s) and Decimal(s)>0 else None


def seed(project, channel):
    if project=='orion' and channel in ('yrl','cian','domclick'):
        return json.loads(Path(__file__).with_name(f'orion-{channel}.json').read_bytes())
    return {'lots':{}, 'sections':{}}


def candidates(channel, root):
    if channel=='cian' and root.tag=='feed':
        for n in root.findall('object'):
            if text(n,'Category')!='newBuildingFlatSale':
                continue
            yield dict(id=text(n,'ExternalId'),number=text(n,'JKSchema/House/Flat/FlatNumber'),
                section=text(n,'JKSchema/House/Name'),plan=text(n,'LayoutPhoto/FullUrl'),
                floor=text(n,'FloorNumber'),square=text(n,'TotalArea'),house=text(n,'JKSchema/House/Id'),
                living=text(n,'LivingArea'),kitchen=text(n,'KitchenArea'),balconies=text(n,'BalconiesCount'),
                loggias=text(n,'LoggiasCount'),name=text(n,'JKSchema/Name'),address=text(n,'Address'),
                complex=text(n,'JKSchema/Id'))
    elif channel=='domclick' and root.tag=='complexes':
        for b in root.findall('complex/buildings/building'):
            for n in b.findall('flats/flat'):
                yield dict(id=text(n,'flat_id'),number=text(n,'apartment'),section=text(b,'name'),
                    house=text(b,'id'),floor=text(n,'floor'),square=text(n,'area'),
                    plan=text(n,'plan') or text(n,'plans/plan'),domrf=text(n,'domrf_id'),
                    living=text(n,'living_area'),kitchen=text(n,'kitchen_area'),
                    year=text(b,'built_year'),quarter=text(b,'ready_quarter'))
    elif channel=='yrl' and root.tag=='realty-feed':
        for n in root.findall('offer'):
            if text(n,'type')!='продажа' or text(n,'category')!='квартира':
                continue
            yield dict(id=n.get('internal-id',''),number=text(n,'location/apartment'),
                section=text(n,'building-section'), floor=text(n,'floor'),square=text(n,'area/value'),
                plan=text(n,"image[@tag='plan']") or text(n,'image'),created=text(n,'creation-date'),
                house=text(n,'yandex-house-id'),complex=text(n,'yandex-building-id'),name=text(n,'building-name'),
                year=text(n,'built-year'),quarter=text(n,'ready-quarter'),living=text(n,'living-space/value'),
                kitchen=text(n,'kitchen-space/value'),address=text(n,'location/address'),
                city=text(n,'location/locality-name'),region=text(n,'location/region'),district=text(n,'location/district'))
    else:
        raise ValueError('Unexpected feed')


def sync(store, project, fetch=download, raw=None):
    key = f'platform-maps/{project}.json'
    record = store.read(key)
    if not record and project!='orion':
        return None
    state = json.loads(record[0]) if record else {'base':ORION}
    base = state['base']
    if not BASE.fullmatch(base) or (project=='orion' and base!=ORION):
        raise ValueError('Invalid project source')
    source = f'published/projects/{project}/avito.xml'
    xml, etag = store.read(source)
    ads = parse(xml)
    if ads.tag!='Ads' or any(n.tag!='Ad' for n in ads):
        raise ValueError('Expected Ads')
    current = {text(n,'Id'):n for n in ads}
    if '' in current or len(current)!=len(ads):
        raise ValueError('Duplicate or missing ID')
    # Hidden plans remain usable as identity evidence, never as output photos.
    original = {}
    if raw:
        for ad in parse(raw).findall('Ad'):
            k = text(ad,'Id')
            if k in current and all(text(ad,f)==text(current[k],f) for f in ('ApartmentNumber','Floor','Square')):
                original[k] = ad
    maps = state.setdefault('maps',{})
    state['pending'],state['failures'] = {},[]
    for channel, filename in FILES.items():
        if channel not in maps:
            maps[channel] = seed(project,channel)
        mapping = maps[channel]
        lots = mapping['lots']
        todo = [k for k in current if k not in lots]
        # Reuse the local registry between new listings, without fetching a second feed per run.
        if todo:
            try:
                rows = list(candidates(channel,parse(fetch(base+filename))))
                if not rows:
                    raise ValueError('Empty feed')
            except (OSError,ValueError,ET.ParseError,LookupError):
                state['failures'].append(channel)
                rows = []
            if channel=='domclick':
                occurrences = Counter(row['id'] for row in rows)
                by_id = {row['id']:row for row in rows if occurrences[row['id']]==1}
                for k,ad in current.items():
                    old = lots.get(k)
                    candidate = by_id.get(old['id']) if old else None
                    if not candidate or not compatible(candidate,ad) or not compatible(old,ad):
                        continue
                    name = old['section']
                    if name!=candidate['section'] or old['plan']!=candidate['plan']:
                        continue
                    if not mapping['sections'].get(name) and candidate['house']:
                        mapping['sections'][name] = candidate['house']
                    if not old.get('domrf') and candidate['domrf']:
                        old['domrf'] = candidate['domrf']
            match(mapping,channel,current,todo,rows,original,maps['cian']['lots'])
        state['pending'][channel] = [k for k,n in current.items()
            if k not in lots or not compatible(lots[k],n)]
    if not record or state!=json.loads(record[0]):
        if store.head(source)!=etag or not store.write(key,json.dumps(state,ensure_ascii=False).encode(),
                'application/json',if_match=record[1] if record else '*'):
            raise RuntimeError('Source or mapping changed during sync')
    return state


def compatible(row, ad):
    return (row['number']==text(ad,'ApartmentNumber') and
            ('floor' not in row or row['floor']==text(ad,'Floor') and area(row['square'])==area(text(ad,'Square'))))


def match(mapping,channel,current,todo,rows,original,bridge):
    lots = mapping['lots']
    used = {r['id'] for r in lots.values()}
    duplicates = Counter(r['id'] for r in rows)
    index = defaultdict(list)
    for r in rows:
        if not (re.fullmatch(r'[0-9]+',r['id']) and r['section'] and r['plan'] and area(r['square'])
                and r['floor'] and r['section'] not in ('__proto__','constructor','prototype')):
            continue
        if channel=='yrl' and not r['created']:
            continue
        index[r['floor'],area(r['square']),r['plan']].append(r)
    proposals = {}
    for k in todo:
        n = current[k]
        number = text(n,'ApartmentNumber')
        if not number:
            continue
        plans = {i.get('url') or (i.text or '').strip() for i in original.get(k,n).findall('Images/Image')}
        linked = bridge.get(k) if channel=='yrl' else None
        def identified(row):
            if row['number']:
                return number==row['number']
            if channel!='yrl':
                return False
            if linked and compatible(linked,n):
                return linked['id']==row['id'] and linked['section']==row['section']
            return len(row['id'])>=5 and k.endswith(row['id'])
        choices = [r for p in plans for r in index.get((text(n,'Floor'),area(text(n,'Square')),p),())
                   if identified(r)]
        if len(choices)==1:
            proposals[k] = dict(choices[0],number=number)
    counts = Counter(r['id'] for r in proposals.values())
    for k,r in proposals.items():
        identity,section = r['id'],r['section']
        if identity in used or duplicates[identity]!=1 or counts[identity]!=1:
            continue
        defaults = mapping.setdefault('defaults',{})
        if any(defaults.get(f) and r.get(f) and defaults[f]!=r[f] for f in ('complex','name')):
            continue
        house = mapping['sections'].get(section)
        if house and r['house'] and house!=r['house']:
            continue
        for field in ('name','complex','city','region','district','address'):
            value = r.pop(field,'')
            if value:
                defaults.setdefault(field,value)
        mapping['sections'][section] = r.pop('house') or house or ''
        if channel in ('yrl','domclick'):
            mapping.setdefault('dates',{}).setdefault(section,{'year':r.pop('year'),'quarter':r.pop('quarter')})
        lots[k] = r


def dom_registry(settings, project):
    raw = settings.get('registry','')
    if not raw and project=='orion':
        raw = Path(__file__).with_name('orion-domrf.csv').read_text(encoding='utf-8-sig')
    index, used = {}, set()
    for i,line in enumerate(raw.splitlines(),1):
        if not line.strip() or re.match(r'"?domrf_id"?[;\t]',line.strip(),re.I):
            continue
        cells = [v.strip().strip('"') for v in re.split(r'[;\t]',line)]
        if not 3<=len(cells)<=5:
            raise ValueError(f'Некорректная строка реестра ДОМ.РФ {i}')
        unit,size,floor = cells[:3]
        number = cells[3] if len(cells)>3 else unit.split('/')[-1]
        key = (cells[4] if len(cells)>4 else '',number)
        if (not number or not re.fullmatch(r'[1-9]\d*/\d+/\d+',unit) or not area(size)
                or not re.fullmatch('[1-9][0-9]*',floor) or unit in used or key in index):
            raise ValueError(f'Ошибка или повтор в реестре ДОМ.РФ {i}')
        used.add(unit)
        index[key] = (unit,area(size),floor)
    return index


def dom_unit(index, settings, row, ad):
    manual = settings.get('ids',{}).get(row['id'])
    if manual:
        return manual
    source = row.get('domrf') or text(ad,'DomRfId')
    number = row['number']
    hit = index.get((row['section'],number)) or index.get(('',number))
    if not hit:
        return source
    unit,size,floor = hit
    actual = area(text(ad,'Square'))
    if (floor!=text(ad,'Floor') or not actual or abs(size-actual)>Decimal('0.01')
            or source and source!=unit):
        raise ValueError('Несовпадение данных ДОМ.РФ для квартиры '+number)
    return unit
