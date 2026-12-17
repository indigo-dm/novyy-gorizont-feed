import {xmlChannel} from './xml-channel.js';

const positive=v=>typeof v==='string' && /^[1-9]\d*$/.test(v);
function validSettings(s) {
  if(!s || (s.registry!==undefined && typeof s.registry!=='string') || !s.ids || !s.sections || JSON.stringify(s).length>256000 ||
      !positive(s.complex) || !['hide','include'].includes(s.cards) || typeof s.planFirst!=='boolean') return false;
  if(!['address','name','company'].every(k=>typeof s[k]==='string' && s[k].trim()) ||
     !['developer','latitude','longitude','phone','developerPhone','site','unitList'].every(k=>typeof s[k]==='string')) return false;
  const rows=Object.values(s.sections);
  return rows.length>0 && rows.every(r=>positive(r?.house) && /^\d{4}$/.test(r.year) && /^[1-4]$/.test(r.quarter)
    && ['','ready','hand_over','unfinished','built'].includes(r.stage)) &&
    Object.entries(s.ids).every(([k,v])=>/^\d+$/.test(k) && typeof v==='string' && /^[\p{L}\d._/-]{1,100}$/u.test(v));
}

const schema={
  complexes:'complex',complex:'id name latitude longitude address images buildings sales_info developer',
  images:'image',buildings:'building',building:'id name floors building_state built_year ready_quarter flats',
  flats:'flat',flat:'flat_id apartment domrf_id floor room plans description renovation price area living_area kitchen_area housing_type',
  plans:'plan',sales_info:'sales_phone',developer:'id name phone site'
};
function countOffers(xml) {
  const header='<?xml version="1.0" encoding="UTF-8"?>\n';
  if(typeof xml!=='string'|| !xml.startsWith(header+'<complexes>') || !xml.endsWith('</complexes>') ||
      new TextEncoder().encode(xml).length>10000000) return 0;
  const stack=[], houses=new Set(), units=new Set(), ids=new Set();
  const tokens=/([^<]*)<(\/?)([a-z_]+)>/gy;
  tokens.lastIndex=header.length;
  while(tokens.lastIndex<xml.length){
    const m=tokens.exec(xml);
    if(!m || /&(?!(?:amp|lt|gt|apos|quot);)|[\x00-\x08\x0b\x0c\x0e-\x1f]/.test(m[1])) return 0;
    const [,value,end,tag]=m;
    if(!end){
      const parent=stack.at(-1);
      if(value.trim() || (!parent ? tag!=='complexes' : !schema[parent.tag]?.split(' ').includes(tag))) return 0;
      if(parent && !['plan','image','building','flat'].includes(tag) && tag in parent.fields) return 0;
      stack.push({tag,fields:{},numbers:new Set()});
      continue;
    }
    const node=stack.pop();
    if(node?.tag!==tag) return 0;
    const f=node.fields, parent=stack.at(-1);
    if(schema[tag]?value.trim():!value.trim()) return 0;
    if(tag==='complexes') return f.complex && tokens.lastIndex===xml.length ? ids.size : 0;
    if(tag==='complex' && (!positive(f.id)||!f.address||!f.buildings||!f.developer)) return 0;
    if(tag==='building'){
      if(!positive(f.id)||houses.has(f.id)||!f.flats) return 0;
      houses.add(f.id);
    }
    if(tag==='flat'){
      if(!positive(f.flat_id)||!f.apartment||!f.domrf_id||!positive(f.floor)||!/^[0-5]$/.test(f.room)||
          !f.plans||!positive(f.price)||+f.price<1500000||!(+f.area>0)||ids.has(f.flat_id)||
          units.has(f.domrf_id)||parent.numbers.has(f.apartment)) return 0;
      ids.add(f.flat_id);units.add(f.domrf_id);parent.numbers.add(f.apartment);
    }
    parent.fields[tag]=value||true;
  }
  return 0;
}
export const domclick=xmlChannel({prefix:'domclick-feeds',filename:'domclick.xml',channel:'domclick',validSettings,countOffers});
