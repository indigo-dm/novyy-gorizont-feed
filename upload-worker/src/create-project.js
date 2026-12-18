// Only add projects created by this service to the configured allowlist.
const managed = 'private/studio-projects.json';
const published = 'published/projects.json';
const slugPattern = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;

export async function withStudioProjects(env) {
  if (!env.ALLOWED_PROJECTS || !env.FEED_STORAGE?.get) return env;
  const object = await env.FEED_STORAGE.get(managed);
  if (!object) return env;
  const slugs = await object.json();
  if (!Array.isArray(slugs) || !slugs.every(s => typeof s === 'string' && slugPattern.test(s))) {
    throw new Error('Invalid managed project list');
  }
  return {...env, ALLOWED_PROJECTS: [env.ALLOWED_PROJECTS, ...slugs].join(',')};
}

async function update(store, key, merge) {
  for (let i = 0; i < 4; i++) {
    const old = await store.get(key);
    const data = old ? await old.json() : null;
    const next = merge(data);
    if (!next) return data;
    const saved = await store.put(key, JSON.stringify(next), {
      onlyIf: old ? {etagMatches: old.etag} : {etagDoesNotMatch: '*'},
      httpMetadata: {contentType: 'application/json; charset=utf-8', cacheControl: 'no-store'}
    });
    if (saved) return next;
  }
  throw new Error('Registry busy');
}

function initialFiles(name, slug) {
  const config = {
    project: name, source_feed_key: slug,
    public_image_base_url: 'https://feed-api.indigo-dm.ru/media/projects/' + slug + '/images',
    brand: {
      green: '#00605C', background_color: '#00605C', green_dark: '#004C49', gold: '#CEAD75',
      gray: '#9B9B9B', white: '#FFFFFF', text_color: '#FFFFFF', subtitle_color: '#9B9B9B',
      promotion_frame_color: '#00605C', promotion_text_color: '#FFFFFF', font: 'Manrope',
      logo: 'logo.svg', key_render: 'key-render.jpg', background_render: '',
      show_key_render: true, show_house_badge: true, show_decoration: true
    },
    houses: {}
  };
  const rules = {version: 2, rules: [], image_settings: {lot_overrides: {}, bulk_rules: []},
    parameter_settings: {lot_values: {}, bulk_rules: []}};
  return {'config.json': config, 'promotion-rules.json': rules, 'assets/.gitkeep': null};
}

const duplicate = 'Это системное имя уже занято. Укажите другое.';
const find = (registry, slug) => registry.projects.find(p => p.slug === slug);

async function createInRepository(env, slug, name, github, githubRaw) {
  const branch = encodeURIComponent(env.GITHUB_SOURCE_BRANCH || 'main');
  const post = (path, body) => github(env, path, {method: 'POST', body: JSON.stringify(body)});
  // Pin all reads to one commit. A non-fast-forward never replaces another manager's edits.
  for (let attempt = 0; attempt < 3; attempt++) {
    const ref = await github(env, '/git/ref/heads/' + branch);
    const sha = ref.object.sha;
    const registry = await (await githubRaw(env, 'projects.json', sha)).json();
    const existing = find(registry, slug);
    if (existing) {
      // Resume a setup if the commit succeeded but the storage update was interrupted.
      return existing.studio_created === true && existing.status === 'setup' && existing.name === name;
    }
    const parent = await github(env, '/git/commits/' + sha);
    const root = await github(env, '/git/trees/' + parent.tree.sha);
    const projects = root.tree.find(e => e.path === 'projects' && e.type === 'tree');
    if (!projects || root.truncated) throw new Error('Missing project tree');
    const folders = await github(env, '/git/trees/' + projects.sha);
    if (folders.truncated) throw new Error('Incomplete project tree');
    if (folders.tree.some(e => e.path.toLowerCase() === slug)) return false;
    registry.projects.push({slug, name, status: 'setup', source_feed_key: slug,
      compatibility_root: false, studio_created: true});
    const blob = (path, value) => ({path, mode: '100644', type: 'blob',
      content: value === null ? '' : JSON.stringify(value, null, 2) + '\n'});
    const tree = [blob('projects.json', registry)];
    for (const [file, value] of Object.entries(initialFiles(name, slug))) {
      tree.push(blob('projects/' + slug + '/' + file, value));
    }
    const snapshot = await post('/git/trees', {base_tree: root.sha, tree});
    const commit = await post('/git/commits', {message: 'Create Feed Studio project ' + slug,
      tree: snapshot.sha, parents: [sha]});
    try {
      await github(env, '/git/refs/heads/' + branch, {
        method: 'PATCH', body: JSON.stringify({sha: commit.sha, force: false})
      });
      return true;
    } catch (error) {
      if (!/^GitHub (409|422):/.test(error.message)) throw error;
    }
  }
  throw new Error('Branch busy');
}

export async function createProject(request, env, origin, {authorize, json, github, githubRaw}) {
  const reply = (data, status) => json(data, status, origin, env);
  if (!await authorize(request, env)) return reply({error:'Войдите в Feed Studio повторно.'}, 401);
  let body;
  try { body = await request.json(); } catch { return reply({error:'Проверьте данные объекта.'}, 400); }
  const name = typeof body?.name === 'string' ? body.name.trim() : '';
  const slug = typeof body?.slug === 'string' ? body.slug.trim() : '';
  if (!name || name.length > 80 || /[\x00-\x1f\x7f]/.test(name) ||
      !slugPattern.test(slug) || slug.length > 48 || ['constructor','prototype'].includes(slug)) {
    return reply({error:'Проверьте название и системное имя объекта.'}, 400);
  }
  const store = env.FEED_STORAGE;
  try {
    const snapshot = await store.get(published);
    if (!snapshot) throw new Error('Missing registry');
    const registry = await snapshot.json();
    const current = find(registry, slug);
    if (current && (current.available || current.name !== name || current.status !== 'setup')) {
      return reply({error:duplicate}, 409);
    }
    if (!await createInRepository(env, slug, name, github, githubRaw)) {
      return reply({error:duplicate}, 409);
    }
    await update(store, managed, data => data?.includes(slug) ? null : [...(data || []), slug]);
    const result = await update(store, published, data => {
      if (find(data, slug)) return null;
      data.projects.push({slug, name, status:'setup', available:false, base:'projects/' + slug});
      return data;
    });
    const project = find(result, slug);
    if (project.name !== name || project.available) return reply({error:duplicate}, 409);
    return reply({project}, current ? 200 : 201);
  } catch {
    return reply({error:'Не удалось завершить создание объекта. Повторите попытку с тем же системным именем.'}, 503);
  }
}
