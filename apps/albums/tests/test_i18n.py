"""The interface follows the language picked in the header (language cookie), else the browser's Accept-Language; English by default."""

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

User = get_user_model()


class TestLanguage(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='reader', password='pw')
        self.client.force_login(self.user)

    def test_english_by_default(self):
        response = self.client.get(reverse('list_projects'))

        self.assertContains(response, '<html lang="en" ', html=False)
        self.assertContains(response, 'New project')

    def test_the_browser_language_is_used(self):
        response = self.client.get(reverse('list_projects'), headers={'accept-language': 'fr-CA,fr;q=0.9,en;q=0.8'})

        self.assertContains(response, '<html lang="fr" ', html=False)
        self.assertContains(response, 'Nouveau projet')
        self.assertContains(response, 'Se déconnecter')

    def test_the_language_cookie_wins_over_the_browser(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'de'

        response = self.client.get(reverse('list_projects'), headers={'accept-language': 'fr'})

        self.assertContains(response, '<html lang="de" ', html=False)
        self.assertContains(response, 'Neues Projekt')
        self.assertContains(response, 'Abmelden')

    def test_an_unsupported_language_falls_back_to_english(self):
        response = self.client.get(reverse('list_projects'), headers={'accept-language': 'ja'})

        self.assertContains(response, 'New project')

    def test_the_header_offers_every_language_under_its_own_name(self):
        response = self.client.get(reverse('list_projects'))

        for name in ('English', 'Français', 'Deutsch'):
            with self.subTest(name=name):
                self.assertContains(response, name)


class TestSetLanguage(TestCase):
    """Django's set_language: public (the login page has the picker too), it stores the cookie and stays on this site."""

    def test_an_anonymous_visitor_picks_a_language(self):
        response = self.client.post(reverse('set_language'), {'language': 'fr', 'next': '/accounts/login/'})

        self.assertRedirects(response, '/accounts/login/', fetch_redirect_response=False)
        self.assertEqual(response.cookies[settings.LANGUAGE_COOKIE_NAME].value, 'fr')

    def test_the_login_page_follows_the_picked_language(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'de'

        response = self.client.get(reverse('account_login'))

        self.assertContains(response, '<html lang="de" ', html=False)
        self.assertContains(response, 'id="language-switcher"', html=False)

    def test_it_never_redirects_to_another_site(self):
        response = self.client.post(reverse('set_language'), {'language': 'de', 'next': 'https://evil.example/'})

        self.assertRedirects(response, '/', fetch_redirect_response=False)

    def test_an_unknown_language_is_not_stored(self):
        response = self.client.post(reverse('set_language'), {'language': 'xx', 'next': '/'})

        self.assertNotIn(settings.LANGUAGE_COOKIE_NAME, response.cookies)
