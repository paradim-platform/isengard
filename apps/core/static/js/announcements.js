// The announcements a browser closed (partials/announcements.html): remembered by their data-announcement key, which changes when
// the announcement is edited, so that an edited one shows again. Without localStorage (private browsing), closing lasts the page.
(() => {
  const STORAGE_KEY = 'isengard.dismissedAnnouncements';
  // The keys kept, the latest ones: enough for every announcement ever shown at once, without growing forever.
  const KEPT = 50;
  const read = () => {
    try {
      const keys = JSON.parse(window.localStorage.getItem(STORAGE_KEY) || '[]');
      return Array.isArray(keys) ? keys : [];
    } catch {
      return [];
    }
  };
  const dismissed = new Set(read());
  document.querySelectorAll('[data-announcement]').forEach((banner) => {
    if (dismissed.has(banner.dataset.announcement)) {
      banner.hidden = true;
    }
  });
  document.addEventListener('click', (event) => {
    const button = event.target.closest('[data-dismiss-announcement]');
    if (!button) {
      return;
    }
    const banner = button.closest('[data-announcement]');
    banner.hidden = true;
    const keys = read().filter((key) => key !== banner.dataset.announcement);
    keys.push(banner.dataset.announcement);
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(keys.slice(-KEPT)));
    } catch {
      // Storage full or forbidden: closed for this page only.
    }
  });
})();
