import {xmlChannel} from './xml-channel.js';

function validSettings(s) {
  const text = v => typeof v === 'string' && v.length < 2048 && !/[\u0000-\u001f]/.test(v);
  if (!s || typeof s.planFirst !== 'boolean' || !s.sections || JSON.stringify(s).length > 16000) return false;
  if (!['complex','company','address','phone','website','mail'].every(k=>text(s[k]))) return false;
  if (!s.company.trim() || !s.address.trim() || !/\d/.test(s.phone) || !/^[1-9]\d*$/.test(s.complex) ||
      s.website && !/^https?:\/\/\S+$/.test(s.website)) return false;
  const sections = Object.entries(s.sections);
  return sections.length > 0 && sections.every(([name,row])=>name.trim() && !['__proto__','constructor','prototype'].includes(name) && row &&
    ['house','year','quarter','stage'].every(k=>text(row[k])) &&
    (!row.house || /^[1-9]\d*$/.test(row.house)) && /^(19|20|21)\d\d$|^2200$/.test(row.year) &&
    /^[1-4]$/.test(row.quarter) && ['','unfinished','built','hand-over'].includes(row.stage));
}

// Accept only the restricted XML emitted by the Studio serializer, no DTD or active markup.
function countOffers(xml) {
  const header = '<?xml version="1.0" encoding="UTF-8"?>\n<realty-feed xmlns="http://webmaster.yandex.ru/schemas/feed/realty/2010-06">';
  if (typeof xml !== 'string' || !xml.startsWith(header) || !xml.endsWith('</realty-feed>')) return 0;
  const stack = [], ids = new Set();
  const tokens = /([^<]*)<(\/?)([a-z-]+)( internal-id="[0-9]+"| tag="plan")?>/gy;
  tokens.lastIndex = header.length;
  let generation = false;
  while (tokens.lastIndex < xml.length) {
    const m = tokens.exec(xml);
    if (!m || /&(?!(?:amp|lt|gt|apos|quot);)|[\u0000-\u0008\u000b\u000c\u000e-\u001f]/.test(m[1])) return 0;
    const [,value,end,tag,attr] = m;
    if (end) {
      if (attr) return 0;
      if (!stack.length) return tag==='realty-feed' && !value.trim() && tokens.lastIndex===xml.length ? ids.size : 0;
      if (stack.pop() !== tag) return 0;
      continue;
    }
    if (value.trim() || stack.length>4 || ['script','style','iframe','object','svg','html'].includes(tag)) return 0;
    if (tag==='offer') {
      if (!generation || stack.length || !attr?.startsWith(' internal-id=') || ids.has(attr)) return 0;
      ids.add(attr);
    } else {
      if (attr && !(tag==='image' && attr===' tag="plan"')) return 0;
      if (!stack.length) {
        if (generation || tag!=='generation-date') return 0;
        generation=true;
      }
    }
    stack.push(tag);
  }
  return 0;
}

export const {api:realtyApi,publicFeed:publicRealty,cleanup:cleanupRealty} = xmlChannel({
  prefix:'realty-feeds',channel:'yrl',filename:'yandex-realty.xml',validSettings,countOffers
});
