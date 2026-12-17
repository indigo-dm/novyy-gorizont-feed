import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import worker from '../upload-worker/src/index.js';
import {cleanupGeneratedFeeds} from '../upload-worker/src/yandex-feed.js';
import {onRequest} from '../pages-gateway/functions/[[path]].js';

class Store {
  records = new Map();
  beforePut = null;
  object(record, body=true) {
    if (!record) return null;
    return {key:record.key,etag:record.etag,httpEtag:`"${record.etag}"`,size:record.bytes.length,uploaded:record.uploaded,body:body ? new Response(record.bytes).body : undefined,
      writeHttpMetadata(headers){if(record.options.httpMetadata?.contentType)headers.set('Content-Type',record.options.httpMetadata.contentType);},
      async text(){return new TextDecoder().decode(record.bytes);},async json(){return JSON.parse(new TextDecoder().decode(record.bytes));}};
  }
  async put(key,value,options={}) {
    if(this.beforePut)await this.beforePut(key);
    const current=this.records.get(key);
    const condition=options.onlyIf;
    if(condition?.get('If-None-Match')==='*'&&current)return null;
    if(condition?.get('If-Match')&&condition.get('If-Match')!==this.object(current)?.httpEtag)return null;
    const bytes=typeof value==='string'?new TextEncoder().encode(value):new Uint8Array(await new Response(value).arrayBuffer());
    const record={key,bytes,options,uploaded:new Date(),etag:createHash('sha256').update(bytes).digest('hex')};
    this.records.set(key,record);return this.object(record,false);
  }
  async get(key){return this.object(this.records.get(key));}
  async head(key){return this.object(this.records.get(key),false);}
  async delete(keys){for(const key of Array.isArray(keys)?keys:[keys])this.records.delete(key);}
  async list({prefix='',cursor='',limit=1000}){
    const all=[...this.records.values()].filter(r=>r.key.startsWith(prefix)&&r.key>cursor).sort((a,b)=>a.key.localeCompare(b.key));
    const selected=all.slice(0,limit);return {objects:selected,truncated:all.length>limit,cursor:selected.at(-1)?.key};
  }
}
const store=new Store();
const password='local-test';
const env={FEED_STORAGE:store,ALLOWED_ORIGIN:'https://frontend.example',ALLOWED_PROJECTS:'orion,teatral',PUBLIC_BASE_URL:'https://public.example',PUBLIC_ACCESS_PASSWORD_HASH:createHash('sha256').update(password).digest('hex')};
const auth={Origin:env.ALLOWED_ORIGIN,Authorization:`Bearer ${password}`};
const key='published/projects/orion/yandex-feed.json';
const sourceKey='published/projects/orion/avito.xml';
const source='<Ads><Ad><Id>1</Id></Ad></Ads>';
await store.put(sourceKey,source,{httpMetadata:{contentType:'application/xml'}});
const csv=url=>'ID,URL,Image,Title,Description,Price,Currency,custom_label_0,custom_label_1,custom_label_2\r\n1,'+url+',https://images.example/1.png,Квартира,Описание,10000000,RUB,Комнат: 2,Этаж: 12,"Площадь: 42,22 м²"\r\n';
async function post(url,extra={},body=csv(url)){
  const form=new FormData();
  const fields={project:'orion',url_template:url,source_etag:(await store.head(sourceKey)).httpEtag,offers:'1',...extra};
  for(const [name,value]of Object.entries(fields))form.set(name,value);
  form.set('file',new File([body],'orion.csv',{type:'text/csv'}));
  const request = new Request('https://worker.example/yandex-feed',{method:'POST',headers:auth,body:form});
  return onRequest({request,env:{FEED_API:{fetch: forwarded => {
    assert.notEqual(forwarded,request,'Multipart body must be rebuilt by gateway');
    return worker.fetch(forwarded,env);
  }}}});
}
const get=path=>worker.fetch(new Request('https://worker.example'+path,{headers:auth}),env);
assert.equal((await get('/data/projects/orion/yandex.csv')).status,404);
assert.equal((await (await get('/yandex-feed?project=orion')).json()).configured,false);
assert.equal(store.records.has(key),false);
const draftSettings={conditions:[{field:'Rooms',op:'eq',value:'2'}],include_ids:[],images:{}};
const saveDraft=(settings,headers=auth)=>worker.fetch(new Request('https://worker.example/yandex-feed/settings',{method:'POST',headers:{...headers,'Content-Type':'application/json'},body:JSON.stringify({project:'orion',settings})}),env);
assert.equal((await saveDraft(draftSettings,{Origin:env.ALLOWED_ORIGIN})).status,401);
assert.equal((await saveDraft({conditions:null})).status,400);
assert.equal((await saveDraft(draftSettings)).status,200);
assert.deepEqual((await (await get('/yandex-feed?project=orion')).json()).draft_settings,draftSettings);
assert.equal(store.records.has(key),false);
assert.equal((await get('/data/projects/orion/yandex.csv')).status,404);
assert.equal((await (await get('/yandex-feed?project=teatral')).json()).draft_settings,undefined);
assert.equal((await worker.fetch(new Request('https://worker.example/yandex-feed?project=orion',{headers:{Origin:env.ALLOWED_ORIGIN}}),env)).status,401);
const xml=await get('/data/projects/orion/avito.xml');
assert.equal(xml.headers.get('Access-Control-Expose-Headers'),'ETag');
assert.ok(xml.headers.get('ETag'));
let response=await post('https://first.example/');
assert.equal(response.status,201);
const first=await response.json();
assert.equal(first.url,'https://public.example/data/projects/orion/yandex.csv');
assert.equal((await (await get('/data/projects/orion/yandex.csv')).text()),csv('https://first.example/'));
assert.equal((await worker.fetch(new Request('https://worker.example/data/projects/orion/yandex.csv'),env)).status,200);
const head=await worker.fetch(new Request('https://worker.example/data/projects/orion/yandex.csv',{method:'HEAD'}),env);
assert.equal(head.status,200);assert.equal(await head.text(),'');assert.match(head.headers.get('Content-Type'),/^text\/csv/);
assert.equal((await get('/data/projects/teatral/yandex.csv')).status,404);
assert.equal((await get('/data/projects/orion/yandex-feed.json')).status,404);
const saved=await (await store.get(key)).text();
assert.equal((await post('javascript:alert(1)')).status,400);
assert.equal((await post('https://new.example/',{source_etag:'"old"'})).status,409);
assert.equal(await (await store.get(key)).text(),saved);
const options={conditions:[{field:'plan_id',op:'eq',value:'plan-a'}],include_ids:['1'],images:{'1':{id:'brand-card',url:'https://images.example/1.png'}}};
await store.put('published/projects/orion/inventory.json',JSON.stringify({items:[]}));
const inventoryEtag=(await store.head('published/projects/orion/inventory.json')).httpEtag;
assert.equal((await post('https://first.example/',{settings:JSON.stringify(options),inventory_etag:'"wrong"'})).status,409);
assert.equal((await post('https://first.example/',{settings:'{"conditions":null}'})).status,400);
assert.equal((await post('https://first.example/',{settings:JSON.stringify(options),source_etag:'W/'+(await store.head(sourceKey)).httpEtag,inventory_etag:'W/'+inventoryEtag})).status,201);
const compressedPointer=await (await store.get(key)).json();
assert.equal(compressedPointer.source_etag,(await store.head(sourceKey)).httpEtag);
assert.equal(compressedPointer.inventory_etag,inventoryEtag);
assert.equal((await post('https://first.example/',{source_etag:'W/"really-old"'})).status,409);
assert.deepEqual((await (await get('/yandex-feed?project=orion')).json()).settings,options);
await store.put('published/projects/orion/inventory.json','{"items":[],"changed":true}');
assert.equal((await (await get('/yandex-feed?project=orion')).json()).source_fresh,false);
response=await post('https://second.example/');
assert.equal(response.status,201);
assert.equal((await response.json()).url,first.url);
assert.equal((await (await get('/yandex-feed?project=orion')).json()).url_template,'https://second.example/');
assert.equal((await (await get('/data/projects/orion/yandex.csv')).text()),csv('https://second.example/'));

// Force two manual requests to commit from the same previous pointer.
let arrivals=0;let release;const barrier=new Promise(resolve=>{release=resolve;});
store.beforePut=async destination=>{if(destination===key){arrivals++;if(arrivals===2)release();await barrier;}};
const concurrent=await Promise.all([post('https://third.example/'),post('https://fourth.example/')]);
assert.deepEqual(concurrent.map(r=>r.status).sort(),[201,409]);
store.beforePut=null;
const pointer=await (await store.get(key)).json();
assert.equal((await (await get('/data/projects/orion/yandex.csv')).text()),csv(pointer.url_template));
await store.put(sourceKey,source+'\n');
assert.equal((await (await get('/yandex-feed?project=orion')).json()).source_fresh,false);

// Retain current/previous versions and all user images; clean only old generated CSVs.
for(const record of store.records.values())record.uploaded=new Date('2020-01-01');
const orphan='yandex-feeds/orion/files/00000000-0000-0000-0000-000000000001.csv';
await store.put(orphan,'orphan');store.records.get(orphan).uploaded=new Date('2020-01-01');
await store.put('uploads/orion/library/user.jpg','user image');store.records.get('uploads/orion/library/user.jpg').uploaded=new Date('2020-01-01');
await cleanupGeneratedFeeds(env);
assert.ok(await store.head(pointer.csv_key));assert.ok(await store.head(pointer.previous_csv_key));
assert.equal(await store.head(orphan),null);assert.ok(await store.head('uploads/orion/library/user.jpg'));
console.log({ok:true,manual_first_only:true,persistent_url:true,replace_url:true,project_isolation:true,auth:true,source_version_checked:true,concurrent_save_protected:true,scoped_cleanup:true});

// An already open tab can still submit the original seven-column schema.
assert.equal((await post('https://legacy.example/',{},csv('https://legacy.example/').replace(',custom_label_0,custom_label_1,custom_label_2','').replace(',RUB,Комнат: 2,Этаж: 12,"Площадь: 42,22 м²"',',RUB'))).status,201);
assert.equal((await post('https://bad.example/',{},csv('https://bad.example/').replace(',custom_label_0,custom_label_1,custom_label_2',',Unknown'))).status,400);
assert.equal((await post('https://previous.example/',{},csv('https://previous.example/').replace(',custom_label_0,custom_label_1,custom_label_2',',Rooms,Floor,Square'))).status,201);
console.log('Expanded and legacy CSV headers accepted; unknown schema rejected');

// Optional fixture from the real browser exporter (qa_realty.cjs).
for (const [fixture,channel,filename] of [[process.argv[2],'yandex-realty','yandex-realty.xml'],[process.argv[3],'cian-feed','cian.xml'],[process.argv[4],'domclick-feed','domclick.xml']]) {
  if (!fixture) continue;
  const {readFileSync}=await import('node:fs');
  const payload=JSON.parse(readFileSync(fixture,'utf8'));
  const endpoint='/'+channel+'?project=orion';
  const path='/data/projects/orion/'+filename;
  const otherKey=(channel==='cian-feed'?'realty-feeds':'cian-feeds')+'/orion/current.json';
  const other=await store.head(otherKey);
  const send=(changes={},headers=auth)=>onRequest({
    request:new Request('https://worker.example'+endpoint,{method:'POST',headers:{...headers,'Content-Type':'application/json'},
      body:JSON.stringify({...payload,...changes})}),
    env:{FEED_API:{fetch:r=>worker.fetch(r,env)}}
  });
  const direct=await store.head(key);
  payload.source_etag=(await store.head(sourceKey)).httpEtag;
  assert.equal((await get(path)).status,404);
  assert.equal((await send({},{Origin:auth.Origin})).status,401);
  assert.equal((await send({source_etag:'old'})).status,409);
  assert.equal((await send({xml:'<invalid/>'})).status,400);
  if(channel==='domclick-feed') {
    assert.equal((await send({xml:payload.xml.replace(/<domrf_id>[^<]+<\/domrf_id>/,'')})).status,400);
    assert.equal((await send({xml:payload.xml.replace(/<price>\d+<\/price>/,'<price>1</price>')})).status,400);
    assert.equal((await get('/domclick-feed?project=teatral')).status,200);
  }
  const first=await send();
  assert.equal(first.status,201);
  const info=await first.json();
  assert.equal(info.url,env.PUBLIC_BASE_URL+path);
  assert.equal((await send()).status,409);
  assert.equal((await (await get(endpoint)).json()).source_fresh,true);
  const publicFile=await worker.fetch(new Request(info.url),env);
  assert.equal(await publicFile.text(),payload.xml);
  assert.match(publicFile.headers.get('Content-Type'),/application\/xml/);
  assert.equal((await worker.fetch(new Request(info.url,{method:'HEAD'}),env)).status,200);
  assert.equal((await get(path.replace('orion','teatral'))).status,404);
  const again=await send({revision:info.revision});
  assert.equal(again.status,201);
  assert.equal((await again.json()).url,info.url);
  await store.put(sourceKey,source+' '+channel);
  assert.equal((await (await get(endpoint)).json()).source_fresh,false);
  assert.equal((await store.head(key)).httpEtag,direct.httpEtag);
  assert.equal((await store.head(otherKey))?.httpEtag,other?.httpEtag);
  console.log(channel,'auth, public GET/HEAD, revision conflicts, stable URL, isolation OK');
}

const extra='/cian-feed?project=teatral';
const extraSource='published/projects/teatral/avito.xml';
const base='https://test.abc-dev.ru/feed/complex/12/';
const saveOther=body=>worker.fetch(new Request('https://worker.example'+extra,{
  method:'POST',headers:{...auth,'Content-Type':'application/json'},body:JSON.stringify(body)
}),env);
await store.put(extraSource,source);
assert.equal((await saveOther({action:'source',base:'https://example.com/'})).status,400);
assert.equal((await saveOther({action:'source',base})).status,200);
assert.equal((await (await get('/yandex-realty?project=teatral')).json()).base,base);
assert.equal((await saveOther({action:'source',base})).status,409);
const sample={lots:{1:{id:'888',number:'1',section:'A'}},sections:{A:''}};
await store.put('platform-maps/teatral.json',JSON.stringify({base,maps:{cian:sample}}));
const mapped=await (await get(extra)).json();
assert.deepEqual(mapped.mapping,sample);
assert.equal(mapped.locked,true);
assert.equal((await saveOther({action:'source',base:base.replace('12','13'),mapping_etag:mapped.mapping_etag})).status,409);
assert.equal((await (await get('/cian-feed?project=orion')).json()).mapping,undefined);
assert.equal((await get('/data/projects/teatral/cian.xml')).status,404);
console.log('Source isolation, allowlist, CAS and project binding OK');

// Local gateway exercise. No network or writes to deployment storage.
const cache=new Map(), tasks=[];
globalThis.caches={default:{
  async match(key){return cache.get(key.url)?.clone()},
  async put(key,value){cache.set(key.url,value)}
}};
let callsMedia=0;
const mediaURL='https://gateway.test/media/uploads/orion/library/lib-470d3ee26ec1974929f9.jpg';
const serve=(url,options={})=>onRequest({request:new Request(url,options),waitUntil:t=>tasks.push(t),
  env:{FEED_API:{async fetch(req){
    callsMedia++;
    if(callsMedia===1) return new Response(null,{status:503});
    if(req.headers.has('Range')) return new Response('a',{status:206});
    if(req.url.includes('ffffffff')) return new Response(null,{status:404});
    return new Response('abc',{headers:{'Content-Type':'image/jpeg','Cache-Control':'public, max-age=300','Content-Length':'3'}});
  }}}});
assert.equal(await (await serve(mediaURL)).text(),'abc');
await Promise.all(tasks);
assert.equal(callsMedia,2);
assert.equal((await serve(mediaURL)).headers.get('X-Feed-Image-Cache'),'HIT');
assert.equal((await serve(mediaURL,{method:'HEAD'})).body,null);
assert.equal(callsMedia,2);
assert.equal((await serve(mediaURL,{headers:{Range:'bytes=0-0'}})).status,206);
assert.equal((await serve(mediaURL.replace('470d3ee2','ffffffff'))).status,404);
assert.equal(cache.size,1);
assert.equal(callsMedia,4);
console.log('Gateway library images: retry, cache, HEAD, Range and 404 OK');
