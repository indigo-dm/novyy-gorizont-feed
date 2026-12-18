import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {resolve} from 'node:path';
import worker from '../upload-worker/src/index.js';

const origin = 'https://local.test';
const service = 'https://local-api.test';
const registry = 'published/projects.json';
const old = {name:'Тест', slug:'test', available:false, status:'setup', base:'projects/test'};
const db = new Map([[registry, JSON.stringify({projects:[old], default_project:'test', build_id:'before'})]]);
const calls = [];
let offline = false, conflict = false, commits = 0, interrupted = false;
const hash = data => createHash('sha256').update(data).digest('hex');
const store = {
  async list() {return {objects:[],truncated:false};},
  async get(key) {
    if (!db.has(key)) return null;
    const value = db.get(key);
    return {etag:hash(value), json:async()=>JSON.parse(value), body:value, httpMetadata:{}};
  },
  async put(key,value,opts) {
    if (key===registry && interrupted) throw Error('offline');
    const prev = await this.get(key);
    if (opts?.onlyIf && (prev ? opts.onlyIf.etagMatches!==prev.etag : opts.onlyIf.etagDoesNotMatch!=='*')) return null;
    db.set(key,value);
    return this.get(key);
  }
};
const env = {FEED_STORAGE:store, ALLOWED_PROJECTS:'test', ALLOWED_ORIGIN:origin,
  GITHUB_REPOSITORY:'local/repo',GITHUB_TOKEN:'test-only', PUBLIC_ACCESS_PASSWORD_HASH:hash('qa')};
const git = {'projects.json':JSON.stringify({projects:[old]}),
  'projects/test/config.json':'{"project":"Тест","brand":{}}',
  'projects/test/promotion-rules.json':'{"version":2,"rules":[]}'};
let pending;
let sourceReply=()=>new Response('<Ads><Ad><Id>1</Id></Ad></Ads>');
globalThis.fetch = async (url,options={})=>{
  const u=new URL(url);
  if (u.host==='feed.example') {
    assert.equal(options.redirect,'manual');
    assert.equal(new Headers(options.headers).has('Authorization'),false);
    return sourceReply(u);
  }
  assert.equal(u.host,'api.github.com');
  const path=u.pathname.replace('/repos/local/repo','');
  calls.push(path);
  if (offline) return new Response('offline',{status:403});
  const data=options.body && JSON.parse(options.body);
  const ok=Response.json.bind(Response);
  if (path==='/git/ref/heads/main') return ok({object:{sha:'head'}});
  if (path==='/git/commits/head') return ok({tree:{sha:'root'}});
  if (path==='/git/trees/root') return ok({sha:'root',tree:[{type:'tree',path:'projects',sha:'folders'}]});
  if (path==='/git/trees/folders') return ok({tree:[{path:'orphan'}]});
  if (path==='/git/trees') {
    assert.equal(data.base_tree,'root');
    assert.equal(data.tree.length,4);
    pending=data.tree;return ok({sha:'tree'});
  }
  if (path==='/git/commits') {assert.deepEqual(data.parents,['head']);return ok({sha:'new'});}
  if (path==='/git/refs/heads/main') {
    assert.equal(data.force,false);
    if(conflict){conflict=false;return new Response('race',{status:422});}
    for(const entry of pending)git[entry.path]=entry.content;
    commits++;return ok({});
  }
  if(path.startsWith('/contents/')){
    const file=path.slice(10);
    if(file.endsWith('/assets'))return ok([]);
    if(file in git)return new Response(git[file]);
  }
  return new Response('missing',{status:404});
};
const request=(path,body,token='qa')=>worker.fetch(new Request(service+path,{
  method:body?'POST':'GET',headers:{Origin:origin,Authorization:'Bearer '+token,'Content-Type':'application/json'},
  body:body?JSON.stringify(body):undefined
}),env);
const create=(name,slug,token)=>request('/project/create',{name,slug},token);
if(!process.argv[2]){
  assert.equal((await create('ЖК Семья','zhk-semya','wrong')).status,401);
  for (const slug of ['../test','aa--b','z'.repeat(49),'constructor',''])assert.equal((await create('ЖК',slug)).status,400);
  assert.equal((await create('ЖК','test')).status,409);
  assert.equal(calls.length,0);
  assert.equal((await create('ЖК','orphan')).status,409);
  conflict=true;interrupted=true;
  assert.equal((await create('ЖК Семья','zhk-semya')).status,503);
  assert.equal(commits,1);
  interrupted=false;
  assert.equal((await create('ЖК Семья','zhk-semya')).status,201);
  assert.equal((await create('ЖК Семья','zhk-semya')).status,200);
  assert.equal((await create('Другое','zhk-semya')).status,409);
  assert.equal(commits,1);
  const projects=JSON.parse(db.get(registry)).projects;
  assert.deepEqual(projects[0],old);
  assert.equal(projects.length,2);
  assert.equal((await request('/project/setup?project=zhk-semya')).status,200);
  assert.equal((await request('/source-feed?project=zhk-semya')).status,200);
  assert.equal((await request('/project/setup?project=unknown')).status,400);
  assert.equal(env.ALLOWED_PROJECTS,'test');
  db.set('published/projects/zhk-semya/avito.xml','<Ads/>');
  assert.equal((await request('/data/projects/zhk-semya/avito.xml')).status,200);
  assert.equal((await request('/source-feed',{project:'zhk-semya',url:'https://feed.example/private'})).status,200);
  assert(!JSON.stringify(git).includes('feed.example'));
  const key='private/source-feeds/zhk-semya.json';
  const before=db.get(key);
  assert.ok(before);
  const save=()=>request('/source-feed',{project:'zhk-semya',url:'https://feed.example/avito.xml?token=hidden'});
  for(const [xml,expected] of [
    ['<?xml version="1.0"?><!-- <Ads/> --><feed><feed_version>2</feed_version><object/></feed>',/Циан/],
    ['<realty-feed xmlns="urn:realty"><offer/></realty-feed>',/Яндекс/],
    ['<complexes><complex/></complexes>',/Домклик/],
    ['<Ads/>',/нет объявлений/],['<Ads><Ad></Ads>',/некорректный/],
    ['<Ads><Foo><Ad/></Foo></Ads>',/определить/],['<!DOCTYPE html><html>',/веб-страниц/],
    ['<rss/>',/определить/],['<yml_catalog/>',/YML/],
    [()=>new Response('',{status:403}),/403/],
    [()=>Response.redirect('http://feed.example/test'),/HTTPS/],
    [()=>{throw Error('hidden')},/загрузить/]
  ]){
    sourceReply=typeof xml==='function'?xml:()=>new Response(xml);
    const response=await save();
    assert.equal(response.status,422);
    const {error}=await response.json();
    assert.match(error,expected);
    assert(!error.includes('hidden'));
    assert.equal(db.get(key),before);
  }
  sourceReply=()=>new Response('<!--ok--><Ads target="Avito.ru"><Ad><Description>'+'я'.repeat(9000)+'</Description></Ad></Ads>');
  assert.equal((await save()).status,200);
  assert.notEqual(db.get(key),before);
  assert(!calls.some(path=>path.includes('issues')));
  console.log('Creation, isolation, credentials, retry, setup and source OK');
}else{
  const {chromium}=await import('playwright');
  const browser=await chromium.launch({executablePath:process.env.CHROME_PATH,headless:true});
  try {
    const page=await browser.newPage({viewport:{width:1366,height:840}});
    page.setDefaultTimeout(6500);
    const errors=[];
    page.on('pageerror',e=>errors.push(e.message));
    let submissions=0;
    await page.route('**/*',async route=>{
      const req=route.request(),u=new URL(req.url());
      if(u.origin===origin){
        const name=u.pathname.slice(1)||'index.html';
        if(name==='access.js')return route.fulfill({contentType:'text/javascript',body:`
          document.body.classList.remove('access-locked');document.querySelector('#access-gate').hidden=true;
          window.FEED_STUDIO_CREDENTIAL={get:()=> 'qa'};
          window.FEED_STUDIO_RUNTIME={serviceRoot:'${service}',dataRoot:'${service}/data'};
          const s=document.createElement('script');s.src='app.js';document.body.appendChild(s);`});
        if(!/^[a-zA-Z0-9._/-]+$/.test(name)||name.includes('..'))return route.abort();
        try{return await route.fulfill({path:resolve(process.argv[2],name)});}catch{return route.abort();}
      }
      if(u.origin!==service)return route.abort();
      const headers={'access-control-allow-origin':origin,'access-control-allow-headers':'authorization,content-type','access-control-allow-methods':'GET,POST,OPTIONS'};
      if(req.method()==='OPTIONS')return route.fulfill({status:204,headers});
      if(u.pathname==='/project/create'){
        submissions++;
        assert.equal(req.headers().authorization,'Bearer qa');
        await new Promise(r=>setTimeout(r,150));
      }
      if(u.pathname==='/data/projects.json')return route.fulfill({body:db.get(registry),headers,contentType:'application/json'});
      const res=await request(u.pathname+u.search,req.postData()?req.postDataJSON():undefined);
      return route.fulfill({status:res.status,body:await res.text(),headers,contentType:'application/json'});
    });
    try {
      await page.goto(origin);
      await page.locator('#source-feed-url').waitFor();
      await page.click('#add-project');
      await page.fill('#new-project-name','ЖК Семья');
      assert.equal(await page.inputValue('#new-project-slug'),'zhk-semya');
      offline=true;
      await page.click('#confirm-project');
      await page.locator('#project-create-status').filter({hasText:'Повторите'}).waitFor();
      assert.equal(await page.inputValue('#new-project-name'),'ЖК Семья');
      offline=false;
      await page.press('#new-project-slug','Enter');
      await page.locator('#confirm-project:disabled').waitFor();
      await page.locator('#confirm-project').evaluate(button=>button.click());
      await page.locator('#project-modal.hidden').waitFor({state:'attached'});
      await page.waitForFunction(()=>document.querySelector('#project-select').value==='zhk-semya' && document.activeElement.id==='source-feed-url');
      await page.reload();
      await page.locator('#source-feed-url').waitFor();
      assert.equal(await page.inputValue('#project-select'),'zhk-semya');
      sourceReply=()=>new Response('<feed><feed_version>2</feed_version><object/></feed>');
      await page.fill('#source-feed-url','https://feed.example/avito.xml');
      await page.click('#save-source-feed');
      await page.locator('#source-feed-detail').filter({hasText:'Циан'}).waitFor();
      assert.equal(await page.inputValue('#source-feed-url'),'https://feed.example/avito.xml');
      assert(!db.has('private/source-feeds/zhk-semya.json'));
      assert.equal(submissions,2);
      assert.equal(commits,1);
      assert.equal(page.context().pages().length,1);
      assert.deepEqual(errors,[]);
      console.log('UI OK: error retained, retry, setup open, one tab');
    }catch(e){console.error(errors,await page.locator('#project-create-status').textContent(),await page.inputValue('#project-select'),page.url());throw e;}
  }finally{await browser.close();}
}
