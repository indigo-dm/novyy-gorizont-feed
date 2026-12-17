import {xmlChannel} from './xml-channel.js';

function validSettings(s) {
  const clean = (v,max) => typeof v==='string' && v.trim() && v.length<=max && !/[\u0000-\u001f]/.test(v);
  if (!s || JSON.stringify(s).length>16000 || !clean(s.name,120) || !clean(s.address,250) ||
      typeof s.phone!=='string' || !/^\+7\d{10}$/.test(s.phone) || typeof s.complex!=='string' ||
      (s.complex && (!/^[1-9]\d{0,9}$/.test(s.complex) || Number(s.complex)>2147483647)) ||
      typeof s.planFirst!=='boolean' || !['hide','include'].includes(s.cards)) return false;
  const sections=Object.entries(s.sections || {});
  return sections.length>0 && sections.every(([name,v])=>name.trim() && !['__proto__','constructor','prototype'].includes(name) &&
    typeof v?.house==='string' && (!v.house || /^[1-9]\d{0,17}$/.test(v.house)));
}

// Accept the serializer's exact element vocabulary, without attributes or DTDs.
const tags=new Set(('Category ExternalId Description Address FlatRoomsCount Phones PhoneSchema CountryCode Number '+
  'TotalArea FloorNumber JKSchema Id Name House Flat FlatNumber LivingArea KitchenArea LoggiasCount '+
  'LayoutPhoto FullUrl IsDefault Photos PhotoSchema BalconiesCount Building FloorsCount BargainTerms Price Currency').split(' '));
function countOffers(xml) {
  const header='<?xml version="1.0" encoding="UTF-8"?>\n<feed><feed_version>2</feed_version>';
  if (typeof xml!=='string' || !xml.startsWith(header) || !xml.endsWith('</feed>')) return 0;
  const ids=new Set(), stack=[];
  const tokens=/([^<]*)<(\/?)([A-Za-z]+)>/gy;
  tokens.lastIndex=header.length;
  let id,defaults,category,price;
  while (tokens.lastIndex<xml.length) {
    const m=tokens.exec(xml);
    if (!m || /&(?!(?:amp|lt|gt|apos|quot);)|[\u0000-\u0008\u000b\u000c\u000e-\u001f]/.test(m[1])) return 0;
    const [,value,end,tag]=m;
    if (!stack.length) {
      if (value.trim()) return 0;
      if (end) return tag==='feed' && tokens.lastIndex===xml.length ? ids.size : 0;
      if (tag!=='object') return 0;
      id=category=price=''; defaults=0;
      stack.push(tag);
    } else if (end) {
      if (stack.pop()!==tag) return 0;
      if (tag==='ExternalId' && stack.length===1) id=value;
      if (tag==='Category' && stack.length===1) category=value;
      if (tag==='Price' && stack.at(-1)==='BargainTerms') price=value;
      if (tag==='IsDefault' && value==='true') defaults++;
      if (tag==='object') {
        if (!/^\d+$/.test(id) || ids.has(id) || defaults!==1 || category!=='newBuildingFlatSale' || !/^[1-9]\d*$/.test(price)) return 0;
        ids.add(id);
      }
    } else {
      if (value.trim() || !tags.has(tag) || stack.length>5) return 0;
      stack.push(tag);
    }
  }
  return 0;
}
export const cian = xmlChannel({prefix:'cian-feeds',channel:'cian',filename:'cian.xml',validSettings,countOffers});
