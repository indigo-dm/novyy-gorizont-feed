"""Run with the Avito XML and the request fixture saved by qa_realty.cjs."""
import json
import sys
import uuid
from pathlib import Path
import xml.etree.ElementTree as ET

from qa_yandex_auto import Store
from yandex_realty import SOURCE, POINTER, ROOT, generate, refresh_realty

xml = Path(sys.argv[1]).read_bytes()
payload = json.loads(Path(sys.argv[2]).read_text(encoding='utf8'))
settings = payload['settings']
generated, count = generate(xml, settings)
manual = ET.fromstring(payload['xml'])
auto = ET.fromstring(generated)
assert count == payload['offers'] == len(manual)-1
assert [ET.tostring(o).strip() for o in manual[1:]] == [ET.tostring(o).strip() for o in auto[1:]]
store = Store()
store.objects[SOURCE] = xml
assert refresh_realty(store, 'orion')['state'] == 'not_configured'
assert refresh_realty(store, 'teatral')['state'] == 'unsupported'


def publish(config):
    revision = str(uuid.uuid4())
    key = ROOT+'files/'+revision+'.xml'
    store.objects[key], n = generate(store.objects[SOURCE], config)
    store.objects[POINTER] = json.dumps(dict(project='orion', xml_key=key, offers=n, revision=revision,
        manual_revision=revision, source_etag=store.head(SOURCE), settings=config)).encode()


def pointer():
    return json.loads(store.objects[POINTER])


def current():
    return ET.fromstring(store.objects[pointer()['xml_key']])


publish(settings)
assert refresh_realty(store, 'orion')['state'] == 'unchanged'
ads = ET.fromstring(xml)
ads.remove(ads[-1])
ads[0].find('Price').text = '12345678'
store.objects[SOURCE] = ET.tostring(ads, encoding='utf-8')
assert refresh_realty(store, 'orion')['offers'] == count-1
assert current()[1].findtext('{*}price/{*}value') == '12345678'
assert current()[1].find('{*}image').get('tag') == 'plan'
last = pointer()
ads[0].find('Id').text = 'unknown'
store.objects[SOURCE] = ET.tostring(ads, encoding='utf-8')
assert refresh_realty(store, 'orion')['state'] == 'validation_error'
assert pointer() == last and b'unknown' in store.objects[ROOT+'error.json']
store.objects[SOURCE] = xml
store.before_commit = lambda: publish({**settings, 'company':'Новое название', 'planFirst':False})
assert refresh_realty(store, 'orion')['state'] == 'unchanged'
assert current()[1].findtext('{*}sales-agent/{*}organization') == 'Новое название'
assert pointer()['offers'] == count
store.objects[SOURCE] = b'<Ads/>'
assert refresh_realty(store, 'orion')['offers'] == 0
assert len(current()) == 1
print('Realty OK: parity, price, removal, invalid update, concurrent settings, empty selection')
