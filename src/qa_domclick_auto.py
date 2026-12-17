"""Offline: pass source Avito, original Domclick, browser request and trial XML."""
import json
import sys
import uuid
from pathlib import Path
import xml.etree.ElementTree as ET

from domclick_feed import generate, refresh_domclick, media_url
from qa_yandex_auto import Store
from platform_mapping import seed, sync, ORION
from realty_storage import SOURCE

xml, original, request, sample = [Path(p).read_bytes() for p in sys.argv[1:]]
body=json.loads(request)
settings=body['settings']
auto,n=generate(xml,settings)
assert n==body['offers']==158
gateway='https://indigo-feed-studio-gateway.pages.dev'
vps='https://feed-api.indigo-dm.ru'
path='/media/projects/demo/images/123/card.jpg?v=2&size=100'
assert media_url(gateway+path)==vps+path
for url in (gateway+'/data/test.xml',gateway+'.example.org'+path,'https://example.org'+path,vps+path):
    assert media_url(url)==url
assert gateway+'/media/' not in auto.decode()
assert vps+'/media/uploads/orion/library/' in auto.decode()


def normalized(data):
    return ET.canonicalize(data,strip_text=True)


def identities(data):
    return {(f.findtext('flat_id'),f.findtext('apartment'))
            for b in ET.fromstring(data).findall('.//building') for f in b.findall('flats/flat')}


assert identities(original)==identities(sample)==identities(auto)
assert normalized(body['xml'])==normalized(auto)
mapping=seed('orion','domclick')
trial_settings=dict(settings,cards='hide',ids={})
assert normalized(generate(xml,trial_settings,trial=True)[0])==normalized(sample)
trial=ET.fromstring(sample)
assert len(trial.findall('.//plan'))==158
assert [g.findtext('id') for g in trial.findall('.//building')]==['182449']
units={k.findtext('domrf_id') for k in trial.findall('.//flat')}
assert len(units)==158 and '59398/1/334' in units and None not in units
assert len(settings['registry'].strip().splitlines())==412
assert normalized(generate(xml,dict(trial_settings,registry=''))[0])==normalized(sample)
other=dict(settings,sections={name:dict(settings['sections']['Орион'],house='12345') for name in mapping['sections']})
demo=generate(xml,other,mapping,'demo')[0]
assert ET.fromstring(demo).findtext('.//building/id')=='12345'
assert gateway+'/media/' not in demo.decode() and vps+'/media/' in demo.decode()
for wrong in (settings['registry'].replace('59398/1/334;42,22;3','59398/1/334;42,22;4'),
              settings['registry']+'\n59398/1/334;42,22;3', ''):
    try:
        generate(xml,dict(other,registry=wrong),mapping,'demo')
    except ValueError:
        continue
    raise AssertionError('Invalid registry accepted')
store=Store()
store.objects[SOURCE]=xml
assert refresh_domclick(store,'teatral')['state']=='unsupported'
assert refresh_domclick(store,'orion')['state']=='not_configured'
root='domclick-feeds/orion/'
pointer=root+'current.json'
revision=str(uuid.uuid4())
key=root+'files/'+revision+'.xml'
store.objects[key]=auto.replace(vps.encode(),gateway.encode())
store.objects[pointer]=json.dumps(dict(project='orion',settings=settings,revision=revision,
    xml_key=key,source_etag=store.head(SOURCE))).encode()
assert refresh_domclick(store,'orion')['state']=='updated'
assert store.objects[json.loads(store.objects[pointer])['xml_key']]==auto
assert refresh_domclick(store,'orion')['state']=='unchanged'
store.objects['platform-maps/orion.json']=json.dumps({'base':ORION,'maps':{'domclick':mapping}}).encode()
ads=ET.fromstring(xml)
ads.remove(ads[-1])
ads[0].find('Price').text='12345678'
store.objects[SOURCE]=ET.tostring(ads,encoding='utf-8')
assert refresh_domclick(store,'orion')['offers']==157
latest=store.objects[pointer]
saved=ET.fromstring(store.objects[json.loads(latest)['xml_key']])
assert saved.findtext('.//price')=='12345678'
ads[0].find('Price').text='500000'
store.objects[SOURCE]=ET.tostring(ads,encoding='utf-8')
assert refresh_domclick(store,'orion')['state']=='validation_error'
assert store.objects[pointer]==latest
store.objects[SOURCE]=xml
assert refresh_domclick(store,'orion')['offers']==158
last=store.objects[pointer]
ads=ET.fromstring(xml)
ads[0].find('Floor').text='99'
store.objects[SOURCE]=ET.tostring(ads,encoding='utf-8')
assert refresh_domclick(store,'orion')['state']=='validation_error'
assert store.objects[pointer]==last
# Simulate a newly mapped lot outside the original 158 and a fresh automatic run.
from copy import deepcopy
ads=ET.fromstring(xml)
extra=deepcopy(ads[0])
new_id='987654321'
source_row=mapping['lots'][extra.findtext('Id')]
available=next(v for v in settings['registry'].splitlines()[1:] if v.split(';')[0] not in units)
expected,size,floor=available.split(';')
number=expected.split('/')[-1]
for tag,value in [('Id',new_id),('ApartmentNumber',number),('Floor',floor),('Square',size.replace(',','.')),('Floors','20')]:
    extra.find(tag).text=value
ads.append(extra)
mapping['lots'][new_id]=dict(source_row,id='99999999',number=number,floor=floor,square=size,domrf='',section='Test')
store.objects[SOURCE]=ET.tostring(ads,encoding='utf-8')
store.objects['platform-maps/orion.json']=json.dumps({'base':ORION,'maps':{'domclick':mapping}}).encode()
assert refresh_domclick(store,'orion')['offers']==159
result=ET.fromstring(store.objects[json.loads(store.objects[pointer])['xml_key']])
assert result.findall('.//flat')[-1].findtext('domrf_id')==expected
print('Domclick OK: 158 IDs, 411 registry, trial and full parity, removal, price, last good, isolation')
