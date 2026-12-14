import {normalizeSettings} from './yandex-options.js';
const MAX_CSV_BYTES = 32 * 1024 * 1024;
const needsInventory = settings => settings.conditions.some(rule => ['plan_id','house_id'].includes(rule.field)) || Object.values(settings.images).some(ref => ref.id);
const HEADER = 'ID,URL,Image,Title,Description,Price,Currency';
// Keep accepting open tabs with the previous CSV schemas.
const CSV_START = new RegExp(`^${HEADER}(?:,Rooms,Floor,Square|,custom_label_0,custom_label_1,custom_label_2)?(?:\\r\\n|\\n)[^\\r\\n]`);
// Cloudflare marks compressed responses as weak; the underlying R2 object
// version remains the quoted hash. Pointer CAS must keep its exact R2 ETag.
const sourceVersion = value => String(value || '').trim().replace(/^W\/(?=")/, '');
const pointerKey = project => `published/projects/${project}/yandex-feed.json`;
const selectionKey = project => `published/projects/${project}/yandex-selection.json`;
const errorKey = project => `yandex-feeds/${project}/error.json`;
const csvPrefix = project => `yandex-feeds/${project}/files/`;

export function validProject(project, env) {
  const allowed = String(env.ALLOWED_PROJECTS || '').split(',').map(value => value.trim()).filter(Boolean);
  return /^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(project) && (!allowed.length || allowed.includes(project));
}

export function validateTemplate(value) {
  const template = String(value || '').trim();
  const tokens = template.match(/\{[^{}]*\}/g) || [];
  if (!template || template.length > 2048 || /\s/.test(template) || tokens.some(token => !['{id}', '{house_id}', '{apartment_number}'].includes(token)) || /[{}]/.test(template.replace(/\{[^{}]*\}/g, ''))) throw new Error('Укажите корректный URL или шаблон страницы предложения.');
  const url = new URL(template.replace(/\{[^{}]*\}/g, '1'));
  if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || template.split('://')[1].split(/[/?#]/)[0].includes('{')) throw new Error('Укажите полный HTTP(S) URL страницы предложения.');
  return template;
}

function validPointer(pointer, project) {
  return pointer?.version === 1 && pointer.project === project && new RegExp(`^yandex-feeds/${project}/files/[a-f0-9-]{36}\\.csv$`).test(pointer.csv_key || '');
}

async function readPointer(env, project) {
  const object = await env.FEED_STORAGE.get(pointerKey(project));
  if (!object) return { object: null, pointer: null };
  const pointer = await object.json();
  if (!validPointer(pointer, project)) throw new Error('Invalid Yandex feed pointer');
  return { object, pointer };
}

function publicUrl(request, env, project, helpers) {
  return `${helpers.publicBase(request, env)}/data/projects/${project}/yandex.csv`;
}

export async function feedStatus(request, env, origin, helpers) {
  if (!(await helpers.authorize(request, env))) return helpers.json({error:'Неверный пароль Feed Studio.'},401,origin,env);
  const project = new URL(request.url).searchParams.get('project') || '';
  if (!validProject(project,env)) return helpers.json({error:'Неизвестный объект.'},400,origin,env);
  if (!helpers.r2Available(env)) return helpers.json({error:'Хранилище временно недоступно.'},503,origin,env);
  const {pointer} = await readPointer(env,project);
  const selectionObject = await env.FEED_STORAGE.get(selectionKey(project));
  const selection = selectionObject ? await selectionObject.json() : null;
  const draft = selection && (!pointer || selection.updated_at > (pointer.manual_at || '')) ? {draft_settings:normalizeSettings(selection.settings),draft_updated_at:selection.updated_at} : {};
  if (!pointer) return helpers.json({project,configured:false,...draft},200,origin,env);
  const source = await env.FEED_STORAGE.head(`published/projects/${project}/avito.xml`);
  const settings = normalizeSettings(pointer.settings);
  const inventory = needsInventory(settings) ? await env.FEED_STORAGE.head(`published/projects/${project}/inventory.json`) : null;
  const errorObject = await env.FEED_STORAGE.get(errorKey(project));
  const error = errorObject ? await errorObject.json() : null;
  const fresh = Boolean(source && source.httpEtag === pointer.source_etag && (!needsInventory(settings) || inventory && inventory.httpEtag === pointer.inventory_etag));
  return helpers.json({project,configured:true,settings,...draft,manual_at:pointer.manual_at,url_template:pointer.url_template,url:publicUrl(request,env,project,helpers),offers:pointer.offers,generated_at:pointer.generated_at,revision:pointer.revision,source_fresh:fresh,error:!fresh && error?.manual_revision === pointer.manual_revision && error?.source_etag === source?.httpEtag ? error.message : ''},200,origin,env);
}

export async function saveSelection(request, env, origin, helpers) {
  if (!(await helpers.authorize(request,env))) return helpers.json({error:'Неверный пароль Feed Studio.'},401,origin,env);
  if (!helpers.r2Available(env)) return helpers.json({error:'Хранилище временно недоступно.'},503,origin,env);
  if (Number(request.headers.get('Content-Length') || 0)>2*1024*1024) return helpers.json({error:'Слишком большой запрос.'},413,origin,env);
  let project,settings;
  try {const body=await request.json();project=String(body.project || '');settings=normalizeSettings(body.settings);}
  catch {return helpers.json({error:'Некорректные условия выборки.'},400,origin,env);}
  if (!validProject(project,env)) return helpers.json({error:'Неизвестный объект.'},400,origin,env);
  const updated_at=new Date().toISOString();
  await env.FEED_STORAGE.put(selectionKey(project),JSON.stringify({project,settings,updated_at}),{httpMetadata:{contentType:'application/json; charset=utf-8',cacheControl:'no-store'}});
  return helpers.json({project,settings,updated_at},200,origin,env);
}

export async function saveFeed(request, env, origin, helpers) {
  if (!(await helpers.authorize(request,env))) return helpers.json({error:'Неверный пароль Feed Studio.'},401,origin,env);
  if (!helpers.r2Available(env)) return helpers.json({error:'Хранилище временно недоступно.'},503,origin,env);
  if (Number(request.headers.get('Content-Length') || 0) > MAX_CSV_BYTES + 2 * 1024 * 1024) return helpers.json({error:'CSV превышает 32 МБ.'},413,origin,env);
  const form = await request.formData();
  const project = String(form.get('project') || '');
  if (!validProject(project,env)) return helpers.json({error:'Неизвестный объект.'},400,origin,env);
  let template;
  try { template = validateTemplate(form.get('url_template')); }
  catch { return helpers.json({error:'Укажите корректный HTTP(S) URL страницы предложения.'},400,origin,env); }
  let settings;
  try { settings = normalizeSettings(JSON.parse(String(form.get('settings') || '{}'))); }
  catch { return helpers.json({error:'Некорректные условия отбора или изображения.'},400,origin,env); }
  const inventoryKey = `published/projects/${project}/inventory.json`;
  const inventoryEtag = needsInventory(settings) ? sourceVersion(form.get('inventory_etag')) : '';
  const inventory = needsInventory(settings) ? await env.FEED_STORAGE.head(inventoryKey) : null;
  if (needsInventory(settings) && (!inventory || !inventoryEtag || inventory.httpEtag !== inventoryEtag)) return helpers.json({error:'Каталог квартир изменился. Обновите выборку и повторите формирование.'},409,origin,env);
  const csv = form.get('file');
  const offers = Number(form.get('offers'));
  if (!(csv instanceof File) || !/^text\/csv(?:;|$)/.test(csv.type) || csv.size < HEADER.length || csv.size > MAX_CSV_BYTES || !Number.isSafeInteger(offers) || offers < 1 || !CSV_START.test(await csv.slice(0,256).text())) return helpers.json({error:'Неверный CSV-файл или файл превышает 32 МБ.'},400,origin,env);
  const sourceKey = `published/projects/${project}/avito.xml`;
  const sourceEtag = sourceVersion(form.get('source_etag'));
  const source = await env.FEED_STORAGE.head(sourceKey);
  if (!source || !sourceEtag || source.httpEtag !== sourceEtag) return helpers.json({error:'Опубликованный фид изменился. Повторите формирование.'},409,origin,env);
  const current = await readPointer(env,project);
  const revision = crypto.randomUUID();
  const csvKey = `${csvPrefix(project)}${revision}.csv`;
  await env.FEED_STORAGE.put(csvKey, await csv.arrayBuffer(), {httpMetadata:{contentType:'text/csv; charset=utf-8',cacheControl:'no-store'}});
  try {
    const latestSource = await env.FEED_STORAGE.head(sourceKey);
    if (!latestSource || latestSource.httpEtag !== sourceEtag || needsInventory(settings) && (await env.FEED_STORAGE.head(inventoryKey))?.httpEtag !== inventoryEtag) {
      await env.FEED_STORAGE.delete(csvKey);
      return helpers.json({error:'Фид обновился во время формирования. Повторите запрос.'},409,origin,env);
    }
    const now = new Date().toISOString();
    const pointer = {version:1,project,revision,manual_revision:revision,url_template:template,settings,inventory_etag:inventoryEtag,csv_key:csvKey,previous_csv_key:current.pointer?.csv_key || '',source_etag:sourceEtag,offers,generated_at:now,manual_at:now};
    const saved = await env.FEED_STORAGE.put(pointerKey(project), JSON.stringify(pointer), {onlyIf:new Headers(current.object ? {'If-Match':current.object.httpEtag} : {'If-None-Match':'*'}),httpMetadata:{contentType:'application/json; charset=utf-8',cacheControl:'no-store'}});
    if (!saved) {
      await env.FEED_STORAGE.delete(csvKey);
      return helpers.json({error:'Другой запрос уже обновил фид. Повторите формирование.'},409,origin,env);
    }
    return helpers.json({project,configured:true,settings,url_template:template,url:publicUrl(request,env,project,helpers),offers,generated_at:now,revision,source_fresh:true},201,origin,env);
  } catch (error) {
    // Keep an unreferenced generated file for scoped maintenance after a failed commit.
    throw error;
  }
}

export async function publicFeed(request, env, project, helpers) {
  if (!validProject(project,env)) return new Response('Not found',{status:404});
  if (!helpers.r2Available(env)) return new Response('Feed temporarily unavailable',{status:503});
  const {pointer} = await readPointer(env,project);
  if (!pointer) return new Response('Feed has not been generated',{status:404,headers:{'Cache-Control':'no-store','Access-Control-Allow-Origin':'*'}});
  const object = request.method === 'HEAD' ? await env.FEED_STORAGE.head(pointer.csv_key) : await env.FEED_STORAGE.get(pointer.csv_key);
  if (!object) return new Response('Feed temporarily unavailable',{status:503});
  return helpers.objectResponse(object,request,'no-store, max-age=0');
}

export async function cleanupGeneratedFeeds(env) {
  if (!env.FEED_STORAGE?.list) return;
  const cutoff = Date.now() - 24 * 60 * 60 * 1000;
  let cursor;
  do {
    const page = await env.FEED_STORAGE.list({prefix:'yandex-feeds/',limit:1000,...(cursor ? {cursor} : {})});
    const active = new Map();
    for (const object of page.objects || []) {
      const match = object.key.match(/^yandex-feeds\/([a-z0-9]+(?:-[a-z0-9]+)*)\/files\/[a-f0-9-]{36}\.csv$/);
      const uploaded = new Date(object.uploaded).getTime();
      if (!match || !Number.isFinite(uploaded) || uploaded >= cutoff) continue;
      const project = match[1];
      if (!active.has(project)) active.set(project,(await readPointer(env,project)).pointer);
      const pointer = active.get(project);
      if (object.key !== pointer?.csv_key && object.key !== pointer?.previous_csv_key) await env.FEED_STORAGE.delete(object.key);
    }
    cursor = page.truncated ? page.cursor : undefined;
  } while (cursor);
}
