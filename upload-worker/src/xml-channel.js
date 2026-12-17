import {validProject} from './yandex-feed.js';

export function xmlChannel({prefix,filename,channel,validSettings,countOffers}) {
  function bind(project) {
    const root = prefix+'/'+project+'/';
    const publicPath = '/data/projects/'+project+'/'+filename;
    const mapKey = 'platform-maps/'+project+'.json';
    const pointerKey = root + 'current.json';
    const sourceKey = 'published/projects/'+project+'/avito.xml';
    const filePattern = new RegExp('^'+root+'files/[a-f0-9-]{36}[.]xml$');
    const maxBytes = 16 * 1024 * 1024;

    async function current(store) {
      const object = await store.get(pointerKey);
      if (!object) return null;
      const data = await object.json();
      if (data.project !== project || !filePattern.test(data.xml_key)) throw Error('Invalid Realty pointer');
      return {data,etag:object.httpEtag};
    }

    async function realtyApi(request,env,origin,h) {
      const reply = (data,status=200)=>h.json(data,status,origin,env);
      if (!await h.authorize(request,env)) return reply({error:'Войдите в Feed Studio повторно.'},401);
      if (!project || !validProject(project,env)) return reply({error:'Недопустимый объект.'},400);
      if (!h.r2Available(env)) return reply({error:'Хранилище недоступно.'},503);
      const store = env.FEED_STORAGE;
      const saved = await store.get(mapKey);
      const version = saved?.httpEtag || '';
      const config = saved ? await saved.json() : {};
      const mapping = config.maps?.[channel];
      const info = {base:config.base || (project==='orion'?'https://maximum.abc-dev.ru/feed/complex/40/':''),
        mapping, mapping_etag:version, pending:config.pending || {}, failures:config.failures || [],
        locked:project==='orion'||Object.values(config.maps || {}).some(m=>Object.keys(m.lots).length)};
      const old = await current(store);
      const url = h.publicBase(request,env) + publicPath;
      const status = (p,fresh,error='')=>({configured:true,url,settings:p.settings,offers:p.offers,
        revision:p.revision,manual_revision:p.manual_revision,generated_at:p.generated_at,source_fresh:fresh,error});
      if (request.method==='GET') {
        if (!old) return reply({configured:false,...info});
        const p = old.data;
        const source = await store.head(sourceKey);
        const fresh = source && source.httpEtag === p.source_etag;
        const failure = (!fresh || (p.mapping_etag||'')!==version) && await (await store.get(root+'error.json'))?.json();
        const reason = failure && failure.revision===p.revision && failure.source_etag===source?.httpEtag ? failure.message : '';
        return reply({...status(p,!!fresh && (p.mapping_etag||'')===version,reason),...info,skipped:p.skipped||[]});
      }
      if (Number(request.headers.get('Content-Length'))>maxBytes) return reply({error:'Слишком большой файл.'},413);
      let body;
      try { body = await request.json(); } catch { return reply({error:'Не удалось прочитать запрос.'},400); }
      if ((body?.mapping_etag||'')!==version) return reply({error:'Таблица соответствий обновилась. Откройте раздел заново.'},409);
      if (body?.action==='source') {
        const base=body.base;
        if (typeof base!=='string' || base.length>256 || !/^https:\/\/[a-z0-9-]+\.abc-dev\.ru\/feed\/complex\/[1-9]\d*\/$/.test(base))
          return reply({error:'Проверьте адрес исходного фида для автосопоставления.'},400);
        if (info.locked && base!==info.base) return reply({error:'Для объекта уже есть подтверждённые соответствия.'},409);
        if (!await store.head(sourceKey)) return reply({error:'Сначала сформируйте фид Авито.'},404);
        if (base!==config.base) {
          const onlyIf=new Headers(saved?{'If-Match':version}:{'If-None-Match':'*'});
          if (!await store.put(mapKey,JSON.stringify({base}),{onlyIf,httpMetadata:{contentType:'application/json'}}))
            return reply({error:'Соответствия изменились. Откройте раздел заново.'},409);
        }
        return reply({configured:!!old,base});
      }
      if (project!=='orion' && (!mapping || !Object.keys(mapping.lots).length))
        return reply({error:'Дождитесь сопоставления квартир объекта.'},409);
      if (!validSettings(body?.settings) || (channel==='yrl' && project!=='orion' &&
          !['name','region','city'].every(k=>typeof body.settings[k]==='string' && body.settings[k].trim()))) return reply({error:'Проверьте настройки объекта и секций.'},400);
      if (body.revision !== (old?.data.revision || '')) return reply({error:'Фид уже обновился. Откройте раздел заново.'},409);
      const etag = (await store.head(sourceKey))?.httpEtag;
      if (!etag || etag!==body.source_etag) return reply({error:'Данные объекта изменились. Повторите формирование.'},409);
      const offers = countOffers(body.xml);
      if (!offers || offers!==body.offers || new TextEncoder().encode(body.xml).length>maxBytes)
        return reply({error:'Проверьте XML и количество квартир.'},400);
      const revision = crypto.randomUUID();
      const key = root+'files/'+revision+'.xml';
      const p = {project,mapping_etag:version,revision,manual_revision:revision,settings:body.settings,source_etag:etag,offers,
        generated_at:new Date().toISOString(),xml_key:key,previous_xml_key:old?.data.xml_key || ''};
      await store.put(key,body.xml,{httpMetadata:{contentType:'application/xml; charset=utf-8',cacheControl:'no-store'}});
      const onlyIf = new Headers(old ? {'If-Match':old.etag} : {'If-None-Match':'*'});
      if ((await store.head(sourceKey))?.httpEtag!==etag || ((await store.head(mapKey))?.httpEtag||'')!==version ||
          !await store.put(pointerKey,JSON.stringify(p),{onlyIf,httpMetadata:{contentType:'application/json',cacheControl:'no-store'}})) {
        await store.delete(key);
        return reply({error:'Данные изменились во время формирования. Откройте раздел заново.'},409);
      }
      return reply({...status(p,true),mapping_etag:version},201);
    }

    async function publicRealty(request,env,h) {
      if (!h.r2Available(env)) return new Response(null,{status:503});
      const store = env.FEED_STORAGE;
      const record = validProject(project,env) && await current(store);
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
  return {
    api(request,env,origin,h) {
      return bind(new URL(request.url).searchParams.get('project')).api(request,env,origin,h);
    },
    publicFeed(request,env,h,project) {
      return bind(project).publicFeed(request,env,h);
    },
    async cleanup(env) {
      const store=env.FEED_STORAGE;
      if (!store?.list) return;
      let cursor;
      const projects=new Set(['orion']);
      do {
        const page=await store.list({prefix:'platform-maps/',limit:1000,...(cursor?{cursor}:{})});
        for (const item of page.objects) {
          const slug=item.key.slice('platform-maps/'.length,-5);
          if (item.key.endsWith('.json') && validProject(slug,env)) projects.add(slug);
        }
        cursor=page.truncated?page.cursor:undefined;
      } while (cursor);
      for(const slug of projects) await bind(slug).cleanup(env);
    }
  };
}
