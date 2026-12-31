const CACHE = 'mobile-remote-v12';

self.addEventListener('install', event => {
  self.skipWaiting();
});

self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys()
      .then(keys => Promise.all(keys.filter(key => key.startsWith('mobile-remote-')).map(key => caches.delete(key))))
      .then(() => self.clients.claim())
  );
});

// 远程对话页面只服务在线实时会话。旧版曾缓存 '/'、'chat.js'，导致改了代码手机仍跑旧界面。
// 这里只缓存静态图标与清单兜底，HTML / JS / CSS 一律直接走网络。
self.addEventListener('fetch', event => {
  const url = new URL(event.request.url);
  if (event.request.method === 'GET' && (url.pathname === '/icon.svg' || url.pathname === '/manifest.webmanifest')) {
    event.respondWith(fetch(event.request).catch(() => caches.match(url.pathname)));
  }
});
