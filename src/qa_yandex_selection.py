import csv
import io
import json
from qa_yandex_auto import Store
from yandex_feed import generate, refresh_project, normalize_settings

project='orion'
source_key='published/projects/orion/avito.xml'
inventory_key='published/projects/orion/inventory.json'
pointer_key='published/projects/orion/yandex-feed.json'
csv_key='yandex-feeds/orion/files/00000000-0000-0000-0000-000000000001.csv'
def xml(ids=('1','2','3'), photo='photo-v1.jpg'):
    return ('<Ads>'+''.join(f'<Ad><Id>{lot}</Id><Rooms>{"1" if lot == "2" else "2"}</Rooms><Floor>5</Floor><Square>60.5</Square><Price>12000000</Price><Decoration>Чистовая</Decoration><Images><Image url="https://images.example/brand-{lot}.png"/><Image url="https://images.example/{photo}"/></Images></Ad>' for lot in ids)+'</Ads>').encode()
def inventory(photo='photo-v1.jpg'):
    return {'items':[{'id':lot,'plan_id':'plan-b' if lot=='2' else 'plan-a','house_id':'h1','feed_images':[{'id':'brand-card','url':f'https://images.example/brand-{lot}.png'},{'id':'photo','url':f'https://images.example/{photo}'}]} for lot in ('1','2','3')]}
settings={'conditions':[{'field':'Rooms','op':'eq','value':'2'},{'field':'plan_id','op':'eq','value':'plan-a'},{'field':'Square','op':'gte','value':'60,5'},{'field':'Floor','op':'lte','value':'5'},{'field':'Decoration','op':'contains','value':'чист'},{'field':'house_id','op':'in','value':'h1; h2'},{'field':'Price','op':'neq','value':'0'}],'images':{'1':{'id':'photo','url':'https://images.example/photo-v1.jpg'}}}
body,count=generate(xml(), 'https://example.test/{id}', 'Тест',settings=settings,inventory=inventory())
rows=list(csv.DictReader(io.StringIO(body.decode())))
assert count==2 and [r['ID'] for r in rows]==['1','3'] and rows[0]['Image'].endswith('photo-v1.jpg')
for invalid in [{'conditions':None},{'conditions':[{'field':'Rooms','op':'BAD','value':'2'}]},{'conditions':[{'field':'Price','op':'gte','value':'NaN'}]},{'include_ids':[1]},{'images':{'1':{'id':'photo','url':'javascript:alert(1)'}}}]:
    try: normalize_settings(invalid)
    except ValueError: pass
    else: raise AssertionError(invalid)
store=Store()
store.objects[source_key]=xml(ids=('1','2'))
store.objects[inventory_key]=json.dumps(inventory()).encode()
store.objects[csv_key]=b'old csv'
store.objects[pointer_key]=json.dumps({'version':1,'project':project,'revision':'initial','manual_revision':'manual','url_template':'https://example.test/{id}','csv_key':csv_key,'source_etag':'old','settings':settings}).encode()
assert refresh_project(store,project,'Тест')['offers']==1
store.objects[source_key]=xml() # New matching lot enters automatically; unrelated lot 2 stays excluded.
assert refresh_project(store,project,'Тест')['offers']==2
pointer=json.loads(store.objects[pointer_key]);assert pointer['settings']==settings
assert refresh_project(store,project,'Тест')['state']=='unchanged'
# Only inventory changes: plan-a -> plan-b for lot 3 must remove it even with identical XML.
data=inventory();data['items'][2]['plan_id']='plan-b';store.objects[inventory_key]=json.dumps(data).encode()
assert refresh_project(store,project,'Тест')['offers']==1
# A chosen stable image ID follows its new URL after the gallery is republished.
store.objects[source_key]=xml(photo='photo-v2.jpg');store.objects[inventory_key]=json.dumps(inventory('photo-v2.jpg')).encode()
assert refresh_project(store,project,'Тест')['state']=='updated'
pointer=json.loads(store.objects[pointer_key]);assert b'https://images.example/photo-v2.jpg' in store.objects[pointer['csv_key']]
previous=store.objects[pointer_key]
store.objects[source_key]=xml(photo='removed.jpg')
assert refresh_project(store,project,'Тест')['state']=='validation_error' and store.objects[pointer_key]==previous
# Exact IDs remain fixed, while conditions continue to apply.
exact={**settings,'include_ids':['3']}
_,count=generate(xml(), 'https://example.test/{id}', 'Тест',settings=exact,inventory=inventory());assert count==1
empty={**settings,'conditions':[{'field':'Rooms','op':'eq','value':'9'}]}
body,count=generate(xml(), 'https://example.test/{id}', 'Тест',allow_empty=True,settings=empty,inventory=inventory());assert count==0 and len(list(csv.reader(io.StringIO(body.decode()))))==1
print({'ok':True,'all_filter_operators':True,'dynamic_membership':True,'inventory_only_change':True,'stable_image_id':True,'missing_image_preserves_feed':True,'exact_ids':True,'empty_selection_auto_removes_offers':True})
