export async function onRequest(context) {
  try {
    const request = context.request;
    const path = new URL(request.url).pathname.replace(/\/+$/, '') || '/';
    let forwardedRequest = request;

    // A multipart body forwarded as the original request stream can arrive at a
    // service binding without its opening boundary. Rebuild upload forms here
    // so the runtime generates a fresh Content-Type boundary matching the body.
    if (request.method === 'POST' && (path === '/' || path === '/upload' || path === '/bulk-upload' || path === '/image-library/upload' || path === '/materials/upload' || path === '/yandex-feed')) {
      const form = await request.formData();
      const headers = new Headers(request.headers);
      headers.delete('Content-Type');
      headers.delete('Content-Length');
      forwardedRequest = new Request(request.url, {
        method: request.method,
        headers,
        body: form,
        redirect: request.redirect
      });
    }

    // Only public, content-addressed library images. Keep range and custom requests untouched.
    const library = ['GET','HEAD'].includes(request.method) && !new URL(request.url).search &&
      /^\/media\/uploads\/[a-z0-9-]+\/library\/lib-[0-9a-f]{20}\.(jpg|jpeg|png|webp)$/.test(path) &&
      !['authorization','range','if-none-match','if-modified-since','if-range'].some(k=>request.headers.has(k));
    const cache = library && globalThis.caches?.default;
    const key = cache && new Request(request.url);
    const cached = cache && await cache.match(key).catch(()=>null);
    if(cached){
      const headers = new Headers(cached.headers);
      headers.set('X-Feed-Image-Cache','HIT');
      return new Response(request.method==='HEAD'?null:cached.body,{headers});
    }
    const api=context.env.FEED_API;
    let response;
    if(library){
      try { response=await api.fetch(request.clone()); }
      catch { /* Retry once below for a failed read. */ }
      if(!response || [500,502,503,504].includes(response.status)){
        if(response?.body) await response.body.cancel().catch(()=>{});
        response=await api.fetch(request);
      }
    } else response=await api.fetch(forwardedRequest);
    const headers = new Headers(response.headers);
    headers.set('X-Feed-Gateway', 'cloudflare-pages');
    if(cache && request.method==='GET' && response.status===200 &&
        headers.get('Content-Type')?.startsWith('image/') && Number(headers.get('Content-Length'))>0 &&
        !headers.has('Set-Cookie') && !headers.has('Content-Range') &&
        /^public\b/i.test(headers.get('Cache-Control')||'')){
      const copy=response.clone();
      const cacheHeaders=new Headers(headers);
      cacheHeaders.set('Cache-Control','public, max-age=300, s-maxage=86400');
      context.waitUntil(cache.put(key,new Response(copy.body,{headers:cacheHeaders})).catch(
        error=>console.warn('Image cache write failed',error.message)));
      headers.set('X-Feed-Image-Cache','MISS');
    }
    return new Response(response.body, {
      status: response.status,
      statusText: response.statusText,
      headers
    });
  } catch (error) {
    console.error('Feed Studio gateway error', error);
    return Response.json(
      { error: 'Feed Studio API временно недоступен.' },
      {
        status: 502,
        headers: {
          'Access-Control-Allow-Origin': '*',
          'Cache-Control': 'no-store',
          'X-Feed-Gateway': 'cloudflare-pages'
        }
      }
    );
  }
}
