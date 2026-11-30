const CACHE_NAME = 'crypto-bot-v2';
const PRECACHE = [
  '/static/manifest.json',
  '/static/icon-192.png',
];

// インストール時にキャッシュ
self.addEventListener('install', e => {
  e.waitUntil(
    caches.open(CACHE_NAME)
      .then(cache => cache.addAll(PRECACHE))
      .then(() => self.skipWaiting())
  );
});

// 古いキャッシュ削除
self.addEventListener('activate', e => {
  e.waitUntil(
    caches.keys().then(keys =>
      Promise.all(keys.filter(k => k !== CACHE_NAME).map(k => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

// ネットワーク優先、失敗時キャッシュ
self.addEventListener('fetch', e => {
  // 静的ファイルだけをキャッシュする (ログインが必要な画面やAPIは保存しない)
  if (e.request.method !== 'GET' || !new URL(e.request.url).pathname.startsWith('/static/')) return;

  e.respondWith(
    fetch(e.request)
      .then(resp => {
        if (resp.ok) {
          const clone = resp.clone();
          caches.open(CACHE_NAME).then(cache => cache.put(e.request, clone));
        }
        return resp;
      })
      .catch(() => caches.match(e.request))
  );
});

// Push通知受信
self.addEventListener('push', e => {
  let data = { title: 'Crypto Bot', body: '新しい通知があります' };
  try {
    data = e.data.json();
  } catch (_) {
    if (e.data) data.body = e.data.text();
  }

  const options = {
    body: data.body || '',
    icon: '/static/icon-192.png',
    badge: '/static/icon-192.png',
    tag: data.tag || 'crypto-bot-' + Date.now(),
    data: { url: data.url || '/analysis' },
    vibrate: [200, 100, 200],
    actions: data.actions || [],
    requireInteraction: true,
  };

  e.waitUntil(self.registration.showNotification(data.title || 'Crypto Bot', options));
});

// 通知クリックでアプリを開く
self.addEventListener('notificationclick', e => {
  e.notification.close();
  const url = e.notification.data?.url || '/analysis';
  e.waitUntil(
    clients.matchAll({ type: 'window', includeUncontrolled: true })
      .then(list => {
        for (const c of list) {
          if (c.url.includes('/analysis') && 'focus' in c) return c.focus();
        }
        return clients.openWindow(url);
      })
  );
});
