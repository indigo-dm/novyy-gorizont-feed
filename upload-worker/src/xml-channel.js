import {validProject} from './yandex-feed.js';

export function xmlChannel({root,publicPath,validSettings,countOffers}) {
const pointerKey = root + 'current.json';
const sourceKey = 'published/projects/orion/avito.xml';
const filePattern = new RegExp('^'+root+'files/[a-f0-9-]{36}[.]xml$');
const maxBytes = 16 * 1024 * 1024;

async function current(store) {
  const object = await store.get(pointerKey);
  if (!object) return null;
  const data = await object.json();
  if (data.project !== 'orion' || !filePattern.test(data.xml_key)) throw Error('Invalid Realty pointer');
  return {data,etag:object.httpEtag};
}

async function realtyApi(request,env,origin,h) {
  const reply = (data,status=200)=>h.json(data,status,origin,env);
  if (!await h.authorize(request,env)) return reply({error:'Войдите в Feed Studio повторно.'},401);
  if (new URL(request.url).searchParams.get('project') !== 'orion' || !validProject('orion',env))
    return reply({error:'Выгрузка доступна только для Ориона.'},400);
  if (!h.r2Available(env)) return reply({error:'Хранилище недоступно.'},503);
  const store = env.FEED_STORAGE;
  const old = await current(store);
  const url = h.publicBase(request,env) + publicPath;
  const status = (p,fresh,error='')=>({configured:true,url,settings:p.settings,offers:p.offers,
    revision:p.revision,manual_revision:p.manual_revision,generated_at:p.generated_at,source_fresh:fresh,error});
  if (request.method==='GET') {
    if (!old) return reply({configured:false});
    const p = old.data;
    const source = await store.head(sourceKey);
    const fresh = source && source.httpEtag === p.source_etag;
    const failure = !fresh && await (await store.get(root+'error.json'))?.json();
    const reason = failure && failure.revision===p.revision && failure.source_etag===source?.httpEtag ? failure.message : '';
    return reply(status(p,!!fresh,reason));
  }
  if (Number(request.headers.get('Content-Length'))>maxBytes) return reply({error:'Слишком большой файл.'},413);
  let body;
  try { body = await request.json(); } catch { return reply({error:'Не удалось прочитать запрос.'},400); }
  if (!validSettings(body?.settings)) return reply({error:'Проверьте настройки объекта и секций.'},400);
  if (body.revision !== (old?.data.revision || '')) return reply({error:'Фид уже обновился. Откройте раздел заново.'},409);
  const etag = (await store.head(sourceKey))?.httpEtag;
  if (!etag || etag!==body.source_etag) return reply({error:'Данные объекта изменились. Повторите формирование.'},409);
  const offers = countOffers(body.xml);
  if (!offers || offers!==body.offers || new TextEncoder().encode(body.xml).length>maxBytes)
    return reply({error:'Проверьте XML и количество квартир.'},400);
  const revision = crypto.randomUUID();
  const key = root+'files/'+revision+'.xml';
  const p = {project:'orion',revision,manual_revision:revision,settings:body.settings,source_etag:etag,offers,
    generated_at:new Date().toISOString(),xml_key:key,previous_xml_key:old?.data.xml_key || ''};
  await store.put(key,body.xml,{httpMetadata:{contentType:'application/xml; charset=utf-8',cacheControl:'no-store'}});
  const onlyIf = new Headers(old ? {'If-Match':old.etag} : {'If-None-Match':'*'});
  if ((await store.head(sourceKey))?.httpEtag!==etag ||
      !await store.put(pointerKey,JSON.stringify(p),{onlyIf,httpMetadata:{contentType:'application/json',cacheControl:'no-store'}})) {
    await store.delete(key);
    return reply({error:'Данные изменились во время формирования. Откройте раздел заново.'},409);
  }
  return reply(status(p,true),201);
}

async function publicRealty(request,env,h) {
  if (!h.r2Available(env)) return new Response(null,{status:503});
  const store = env.FEED_STORAGE;
  const record = validProject('orion',env) && await current(store);
  if (!record) return new Response(null,{status:404,headers:{'Cache-Control':'no-store'}});
  const file = await store[request.method==='HEAD'?'head':'get'](record.data.xml_key);
  if (!file) return new Response(null,{status:503});
  const response = h.objectResponse(file,request,'no-store');
  response.headers.set('Content-Security-Policy',"default-src 'none'; sandbox");
  return response;
}

async function cleanupRealty(env) {
  const store = env.FEED_STORAGE;
  if (!store?.list) return;
  let cursor;
  do {
    const page = await store.list({prefix:root+'files/',limit:1000,...(cursor?{cursor}:{})});
    const live = (await current(store))?.data;
    if (!live) return;
    for (const item of page.objects) {
      if (filePattern.test(item.key) && item.key!==live.xml_key && item.key!==live.previous_xml_key &&
          new Date(item.uploaded).getTime()<Date.now()-86400000) await store.delete(item.key);
    }
    cursor = page.truncated ? page.cursor : undefined;
  } while (cursor);
}

return {api:realtyApi,publicFeed:publicRealty,cleanup:cleanupRealty};
}
