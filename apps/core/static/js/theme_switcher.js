// The theme switcher of the header (partials/theme_switcher.html): turns the page to the other theme at once (the data-theme of
// <html>, which the light colors of styles.css hang on) and stores the choice in the cookie the button names (data-cookie), for
// data-max-age seconds, so that the server draws the next pages in it (apps/core/theme.py). The cookie is only read by the
// server: not HttpOnly, as this script writes it; Secure over HTTPS. A static file, like copy_field.js: cached once rather
// than repeated in every page (test_budgets).
document.getElementById('theme-switcher')?.addEventListener('click', (event) => {
    const button = event.currentTarget;
    const root = document.documentElement;
    const theme = root.dataset.theme === 'light' ? 'dark' : 'light';
    root.dataset.theme = theme;
    button.title = theme === 'light' ? button.dataset.titleLight : button.dataset.titleDark;
    button.setAttribute('aria-label', button.title);
    const secure = location.protocol === 'https:' ? '; Secure' : '';
    document.cookie = `${button.dataset.cookie}=${theme}; Path=/; Max-Age=${button.dataset.maxAge}; SameSite=Lax${secure}`;
});
