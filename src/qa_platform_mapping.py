"""Offline: python src/qa_platform_mapping.py <Avito> <Cian> <YRL> <Domclick>."""
import copy
import json
from pathlib import Path
import sys
import uuid
import xml.etree.ElementTree as ET

from platform_mapping import FILES, sync, seed
from qa_yandex_auto import Store
from cian_feed import refresh_cian
from yandex_realty import refresh_realty

store = Store()
project = 'demo'
source = 'published/projects/demo/avito.xml'
key = 'platform-maps/demo.json'
xml, *feeds = [Path(p).read_bytes() for p in sys.argv[1:]]
urls = dict(zip(FILES.values(),feeds))
base = 'https://test.abc-dev.ru/feed/complex/12/'
calls = []


def fetch(url):
    assert url.startswith(base)
    calls.append(url)
    return urls[url[len(base):]]


def save(ads):
    store.objects[source] = ET.tostring(ads, encoding='utf-8')


assert sync(store,project,fetch) is None
store.objects[key] = json.dumps({'base':base}).encode()
ads = ET.fromstring(xml)
last = ads[-1]
ads.remove(last)
save(ads)
state = sync(store,project,fetch)
assert len(calls)==3
for channel,m in state['maps'].items():
    assert len(m['lots'])==157 and not state['pending'][channel]
    if channel!='domclick':
        original = seed('orion',channel)
        assert all(row['id']==original['lots'][k]['id'] for k,row in m['lots'].items())
sync(store,project,fetch)
assert len(calls)==3
ads.append(last)
save(ads)


def unavailable(url):
    if url.endswith('cian.xml'):
        raise TimeoutError()
    return fetch(url)


state = sync(store,project,unavailable)
assert state['failures']==['cian'] and state['pending']['cian']==[last.findtext('Id')]
assert len(state['maps']['yrl']['lots'])==158
settings = dict(name='Demo',company='Company',phone='+71234567890',address='Example',cards='hide',
    planFirst=True,city='City',region='Region',district='',website='',mail='',complex='123',
    sections={k:dict(house='',year='2028',quarter='1',stage='') for k in state['maps']['yrl']['sections']})
for prefix in ['cian','realty']:
    root = prefix+'-feeds/demo/'
    revision = str(uuid.uuid4())
    store.objects[root+'current.json'] = json.dumps(dict(project=project,xml_key=root+'files/'+revision+'.xml',
        revision=revision,source_etag='old',settings=settings)).encode()
assert refresh_cian(store,project)['offers']==157
assert refresh_realty(store,project)['offers']==158
ptr = json.loads(store.objects['realty-feeds/demo/current.json'])
assert b'<building-name>Demo</building-name>' in store.objects[ptr['xml_key']]
calls.clear()
state = sync(store,project,fetch)
assert calls==[base+'cian.xml']
assert refresh_cian(store,project)['offers']==158
assert refresh_cian(store,project)['state']=='unchanged'
calls.clear()
ads.remove(last)
save(ads)
sync(store,project,fetch)
assert refresh_cian(store,project)['offers']==157
ads.append(last)
save(ads)
sync(store,project,fetch)
assert not calls and refresh_cian(store,project)['offers']==158
other = copy.deepcopy(last)
other.find('Id').text = '900001'
ads.append(other)
save(ads)
state = sync(store,project,fetch)
assert all(v==['900001'] for v in state['pending'].values())
assert refresh_cian(store,project)['offers']==158
assert refresh_realty(store,project)['offers']==158
assert not any('orion' in k for k in store.objects)
store.objects[key]=json.dumps({'base':base}).encode()
state=sync(store,project,fetch)
assert len(state['pending']['cian'])==2
assert len(state['pending']['domclick'])==2
ads.remove(other)
ads[-1].find('Images').clear()
save(ads)
store.objects[key]=json.dumps({'base':base}).encode()
state=sync(store,project,fetch,raw=xml)
assert not any(state['pending'].values())
assert refresh_cian(store,project)['state']=='validation_error'
assert store.head('cian-feeds/demo/current.json')
ads[-1].find('Images').append(ET.Element('Image',url='https://example.test/allowed.jpg'))
save(ads)
assert refresh_cian(store,project)['offers']==158
result=ET.fromstring(store.objects[json.loads(store.objects['cian-feeds/demo/current.json'])['xml_key']])
assert [node.text for node in result[-1].findall('.//FullUrl')]==['https://example.test/allowed.jpg']
print('OK: 158 lots, 3 channels, isolation, partial outage, retry, stable IDs, removal, return, ambiguity')
