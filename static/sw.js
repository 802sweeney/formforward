// Exists only so Chrome treats /today as an installable app. Deliberately
// caches nothing: the page is only useful with live data, so a stale offline
// copy would be worse than the "couldn't reach the server" message.
self.addEventListener('fetch', () => {});
