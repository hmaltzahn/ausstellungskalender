// Minimaler Service Worker: nötig, damit Android die Seite als App installieren kann.
// Er speichert nichts zwischen, alle Anfragen gehen direkt ins Netz.
self.addEventListener('install',()=>self.skipWaiting());
self.addEventListener('activate',e=>e.waitUntil(self.clients.claim()));
self.addEventListener('fetch',()=>{});
