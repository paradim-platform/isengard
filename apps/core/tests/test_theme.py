"""The color theme of the pages (apps/core/theme.py): dark by default, light when the ``theme`` cookie says so, read by the
server so that ``<html data-theme>`` is right from the first paint, on every layout (pages, sign-in, 404)."""

from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import translation

from apps.core import theme


class ThemeOfTests(SimpleTestCase):
    def theme_with(self, **cookies) -> str:
        request = RequestFactory().get('/')
        request.COOKIES.update(cookies)
        return theme.theme_of(request)

    def test_dark_without_a_cookie(self):
        self.assertEqual(self.theme_with(), 'dark')

    def test_the_cookie_chooses(self):
        self.assertEqual(self.theme_with(theme='light'), 'light')
        self.assertEqual(self.theme_with(theme='dark'), 'dark')

    def test_an_unknown_value_falls_back_to_dark(self):
        for value in ('LIGHT', 'blue', '', '"><script>alert(1)</script>'):
            with self.subTest(value=value):
                self.assertEqual(self.theme_with(theme=value), 'dark')


class ThemedPagesTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='frodo', password='x')
        # LocaleMiddleware leaves the language of a request active in this thread, for the next tests.
        self.addCleanup(translation.deactivate)

    def test_sign_in_page_is_dark_by_default_and_has_the_switcher(self):
        response = self.client.get(reverse('account_login'))

        self.assertContains(response, 'data-theme="dark"')
        self.assertContains(response, 'id="theme-switcher"')
        self.assertContains(response, 'title="Switch to light theme"')

    def test_sign_in_page_follows_the_cookie(self):
        self.client.cookies['theme'] = 'light'

        response = self.client.get(reverse('account_login'))

        self.assertContains(response, 'data-theme="light"')
        self.assertContains(response, 'title="Switch to dark theme"')

    def test_signed_in_page_follows_the_cookie(self):
        self.client.force_login(self.user)
        self.client.cookies['theme'] = 'light'

        response = self.client.get(reverse('list_projects'))

        self.assertContains(response, 'data-theme="light"')
        self.assertContains(response, 'id="theme-switcher"', count=1)
        # Both logos: the light theme shows the one drawn for a light background.
        self.assertContains(response, 'images/isengard-logo.svg')
        self.assertContains(response, 'images/isengard-logo-on-light.svg')

    def test_page_not_found_follows_the_cookie(self):
        self.client.force_login(self.user)
        self.client.cookies['theme'] = 'light'

        response = self.client.get('/no/such/page/')

        self.assertContains(response, 'data-theme="light"', status_code=404)

    def test_an_unknown_cookie_is_not_rendered(self):
        self.client.cookies['theme'] = '"><script>alert(1)</script>'

        response = self.client.get(reverse('account_login'))

        self.assertContains(response, 'data-theme="dark"')
        self.assertNotContains(response, '<script>alert(1)</script>')

    def test_the_switcher_stores_the_choice_in_the_theme_cookie_for_a_year(self):
        response = self.client.get(reverse('account_login'))

        self.assertContains(response, f'data-cookie="theme" data-max-age="{365 * 24 * 3600}"')
        self.assertContains(response, 'js/theme_switcher.js')
        script = (Path(settings.BASE_DIR) / 'apps/core/static/js/theme_switcher.js').read_text()
        self.assertIn('`${button.dataset.cookie}=${theme}; Path=/; Max-Age=${button.dataset.maxAge}; SameSite=Lax${secure}`', script)


class SwitcherTranslationTests(SimpleTestCase):
    def render(self, ui_theme: str) -> str:
        context = {'ui_theme': ui_theme, 'ui_theme_cookie': theme.COOKIE_NAME, 'ui_theme_cookie_age': theme.COOKIE_AGE}
        return render_to_string('partials/theme_switcher.html', context)

    def test_labels_are_translated(self):
        for language, to_light, to_dark in (('fr', 'Passer au thème clair', 'Passer au thème sombre'), ('de', 'Zum hellen Design wechseln', 'Zum dunklen Design wechseln')):
            with self.subTest(language=language), translation.override(language):
                html = self.render('dark')
                self.assertIn(f'title="{to_light}"', html)
                self.assertIn(f'data-title-light="{to_dark}"', html)


class LightPaletteTests(SimpleTestCase):
    """The light theme redefines the palette variables the templates read (styles.css): each one only once."""

    def test_each_variable_is_redefined_once(self):
        css = (Path(settings.BASE_DIR) / 'theme/static_src/src/styles.css').read_text()
        block = css.split(':root[data-theme="light"] {', 1)[1].split('}', 1)[0]
        names = [line.split(':', 1)[0].strip() for line in block.splitlines() if line.strip().startswith('--color-')]

        self.assertIn('--color-white', names)
        self.assertIn('--color-slate-950', names)
        self.assertEqual(len(names), len(set(names)))
