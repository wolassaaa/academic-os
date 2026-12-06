/* Service worker for the "now" page. It keeps the page shell only, so the installed app opens offline and can say
   "连不上". It never touches /api/: data is always fetched live, or the page shows that it could not be. */
'use strict';
const VERSION='now-shell-v1';
const SHELL=['now.html','now.css','now.js','now-model.js','material.css','manifest.webmanifest','now-icon.svg','now-icon-192.png','apple-touch-icon.png'];
const BASE=new URL('./',self.location.href).pathname;
const SHELL_PATHS=new Set(SHELL.map(name=>BASE+name));

self.addEventListener('install',event=>{
  event.waitUntil(caches.open(VERSION).then(cache=>cache.addAll(SHELL)).then(()=>self.skipWaiting()));
});

self.addEventListener('activate',event=>{
  event.waitUntil(caches.keys()
    .then(keys=>Promise.all(keys.filter(key=>key.startsWith('now-shell-')&&key!==VERSION).map(key=>caches.delete(key))))
    .then(()=>self.clients.claim()));
});

self.addEventListener('fetch',event=>{
  const url=new URL(event.request.url);
  if(url.origin!==self.location.origin||url.pathname.startsWith('/api/'))return;
  if(event.request.method!=='GET'||!SHELL_PATHS.has(url.pathname))return;
  // Network first, so a new version shows at once; the cached shell is only for when the network is gone.
  event.respondWith(fetch(event.request).then(response=>{
    if(response.ok&&!response.redirected){const copy=response.clone();caches.open(VERSION).then(cache=>cache.put(url.pathname,copy));}
    return response;
  }).catch(()=>caches.match(url.pathname).then(hit=>hit||Response.error())));
});
