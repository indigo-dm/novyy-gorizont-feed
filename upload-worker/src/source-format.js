import { SaxesParser } from 'saxes';

// Identify the format before saving. Full XML and lot validation remains in the build.
const prefixLimit = 8192;
const wrong = platform => ({
  platform,
  error: 'По ссылке найден фид для ' + platform + '. Нужен XML Авито. Адрес не сохранён.'
});
const unknown = {error:'Не удалось определить площадку. Нужен XML Авито с корневым тегом <Ads> и объявлениями <Ad>. Адрес не сохранён.'};
const invalid = {error:'Получен некорректный XML. Проверьте ссылку на выгрузку Авито. Адрес не сохранён.'};

function publicSource(url) {
  const host = url.hostname.toLowerCase().replace(/\.$/, '');
  return url.protocol === 'https:' && !url.username && !url.password &&
    host.includes('.') && !host.includes(':') && !/^\d+(\.\d+){3}$/.test(host) &&
    !/(^|\.)(localhost|local|internal|home|lan)$/.test(host);
}

function classify(bytes, complete) {
  const encoding = bytes[0] === 255 && bytes[1] === 254 ? 'utf-16le'
    : bytes[0] === 254 && bytes[1] === 255 ? 'utf-16be'
    : /encoding\s*=\s*["']windows-1251["']/i.test(new TextDecoder().decode(bytes.subarray(0,160))) ? 'windows-1251' : 'utf-8';
  let root, depth = 0, ad = false, identified;
  try {
    const text = new TextDecoder(encoding, {fatal:true}).decode(bytes, {stream:!complete});
    if (!text.trim()) return unknown;
    if (/^\s*(?:<!doctype\s+html\b|<html\b)/i.test(text)) return {error:'Ссылка открывает веб-страницу. Укажите прямую ссылку на XML Авито. Адрес не сохранён.'};
    const parser = new SaxesParser({xmlns:true});
    parser.on('doctype', () => { throw invalid; });
    parser.on('opentag', tag => {
      depth++;
      if (depth === 1) {
        root = tag.local;
        if (root === 'realty-feed') identified = wrong('Яндекс Недвижимости');
        else if (root === 'complexes') identified = wrong('Домклика');
        else if (root === 'yml_catalog') identified = {error:'Обнаружен формат YML. Укажите XML Авито. Адрес не сохранён.'};
        else if (root === 'html') identified = {error:'Вместо XML получена веб-страница. Адрес не сохранён.'};
        else if (root !== 'feed' && (root !== 'Ads' || tag.uri)) identified = unknown;
      } else if (depth === 2) {
        if (root === 'feed' && ['feed_version','object'].includes(tag.local)) identified = wrong('Циан');
        if (root === 'Ads') {
          if (tag.name !== 'Ad' || tag.uri) identified = unknown;
          else ad = true;
        }
      }
      if (identified || (ad && !complete)) throw identified || 'avito';
    });
    parser.on('closetag', () => { depth--; });
    parser.write(text);
    if (complete) parser.close();
  } catch (e) {
    if (e === 'avito') return null;
    return identified || invalid;
  }
  if (root === 'Ads' && !ad && complete) return {error:'В фиде Авито нет объявлений <Ad>. Адрес не сохранён.'};
  return ad ? null : unknown;
}

export async function inspectSource(url, project) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 15000);
  try {
    for (let hop = 0; hop <= 3; hop++) {
      if (!publicSource(url)) return {error:'Укажите публичную HTTPS-ссылку на фид. Адрес не сохранён.'};
      const response = await fetch(url.href, {
        method:'GET', redirect:'manual', signal:controller.signal,
        headers:{'User-Agent':'feed-studio/' + project, 'Cache-Control':'no-cache'}
      });
      if ([301,302,303,307,308].includes(response.status) && response.headers.has('location')) {
        response.body?.cancel().catch(()=>{});
        url = new URL(response.headers.get('location'), url);
        continue;
      }
      if (response.status !== 200 || !response.body) {
        response.body?.cancel().catch(()=>{});
        return {error:'Источник не вернул файл (HTTP ' + response.status + '). Проверьте доступность ссылки. Адрес не сохранён.'};
      }
      const reader = response.body.getReader();
      const bytes = new Uint8Array(prefixLimit + 1);
      let size = 0;
      try {
        while (size < bytes.length) {
          const {value,done} = await reader.read();
          if (done) break;
          const part = value.subarray(0,bytes.length-size);
          bytes.set(part,size);
          size += part.length;
        }
      } finally {
        reader.cancel().catch(()=>{});
      }
      return classify(bytes.subarray(0,Math.min(size,prefixLimit)),size <= prefixLimit);
    }
    return {error:'Слишком много перенаправлений. Укажите прямую ссылку на XML Авито. Адрес не сохранён.'};
  } catch {
    return {error:'Не удалось загрузить фид для проверки. Проверьте доступность ссылки и повторите попытку. Адрес не сохранён.'};
  } finally {
    clearTimeout(timeout);
  }
}
