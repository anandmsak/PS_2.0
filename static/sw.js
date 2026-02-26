// static/sw.js

// Cache name (change version number to force update when you change files)
const CACHE_NAME = 'prism-safe-cache-v1';

// List of files to cache immediately when service worker installs
const FILES_TO_CACHE = [
    '/',
    '/static/style.css',
    '/static/manifest.json',
    '/static/icons/icon-192.png',
    '/static/icons/icon-512.png',
    // Add more static files if you want them available offline
    // e.g. '/login', '/user', images, fonts, etc.
    // Do NOT add dynamic Flask routes here (like /dashboard) — they are server-rendered
];

// Install event: cache important static assets
self.addEventListener('install', event => {
    console.log('[Service Worker] Installing...');

    event.waitUntil(
        caches.open(CACHE_NAME)
            .then(cache => {
                console.log('[Service Worker] Caching app shell');
                return cache.addAll(FILES_TO_CACHE);
            })
            .catch(error => {
                console.error('[Service Worker] Cache addAll failed:', error);
            })
    );

    // Skip waiting so new service worker activates immediately
    self.skipWaiting();
});

// Activate event: clean up old caches
self.addEventListener('activate', event => {
    console.log('[Service Worker] Activating...');

    event.waitUntil(
        caches.keys().then(cacheNames => {
            return Promise.all(
                cacheNames.map(cacheName => {
                    if (cacheName !== CACHE_NAME) {
                        console.log('[Service Worker] Deleting old cache:', cacheName);
                        return caches.delete(cacheName);
                    }
                })
            );
        })
    );

    // Take control of the page immediately
    self.clients.claim();
});

// Fetch event: serve from cache first, then network (cache-first strategy)
self.addEventListener('fetch', event => {
    // Skip non-GET requests and requests to external domains
    if (event.request.method !== 'GET' || !event.request.url.startsWith(self.location.origin)) {
        event.respondWith(fetch(event.request));
        return;
    }

    event.respondWith(
        caches.match(event.request)
            .then(cachedResponse => {
                // Return cached response if found
                if (cachedResponse) {
                    return cachedResponse;
                }

                // Otherwise fetch from network
                return fetch(event.request).then(networkResponse => {
                    // Don't cache non-200 responses or non-basic responses
                    if (!networkResponse || networkResponse.status !== 200 || networkResponse.type !== 'basic') {
                        return networkResponse;
                    }

                    // Cache the new response for next time
                    const responseToCache = networkResponse.clone();
                    caches.open(CACHE_NAME)
                        .then(cache => {
                            cache.put(event.request, responseToCache);
                        });

                    return networkResponse;
                });
            })
            .catch(() => {
                // Optional: fallback page if offline and not cached
                // return caches.match('/offline.html'); // you can create this later
            })
    );
});