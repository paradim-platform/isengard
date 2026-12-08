"""The 404 page (apps.core.errors.page_not_found): one of several texts at random, translated, for unknown URLs and Http404 alike."""

from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import translation

from apps.core.errors import LOST_MESSAGES


def pick(index: int):
    return patch('apps.core.errors.random.choice', side_effect=lambda messages: messages[index])


class PageNotFoundTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='frodo', password='x')
        self.client.force_login(self.user)
        # LocaleMiddleware leaves the language of a fr or de request active in this thread, for the next tests.
        self.addCleanup(translation.deactivate)

    def test_unknown_url_shows_the_drawn_text(self):
        with pick(2):
            response = self.client.get('/no/such/page/')

        self.assertEqual(response.status_code, 404)
        self.assertTemplateUsed(response, '404.html')
        self.assertContains(response, '404 - Dead end', status_code=404)
        self.assertContains(response, 'Fly, you fools!... Or simply use the button below to find your way back.', status_code=404)
        self.assertContains(response, f'href="{reverse("index")}"', status_code=404)
        self.assertContains(response, 'Flee to the home page', status_code=404)
        self.assertNotContains(response, '404 - Trail lost', status_code=404)

    def test_each_text_can_be_drawn(self):
        for index, message in enumerate(LOST_MESSAGES):
            with self.subTest(index=index), pick(index):
                response = self.client.get('/no/such/page/')

                for text in message.values():
                    self.assertContains(response, str(text), status_code=404)

    def test_texts_are_drawn_from_all_four(self):
        with patch('apps.core.errors.random.choice', return_value=LOST_MESSAGES[0]) as choice:
            self.client.get('/no/such/page/')

        choice.assert_called_once_with(LOST_MESSAGES)
        self.assertEqual(len(LOST_MESSAGES), 4)

    def test_http404_raised_by_a_view_shows_the_same_page(self):
        with pick(0):
            response = self.client.get(reverse('album_studies', args=['zzzzzzzz']))

        self.assertContains(response, '404 - This tunnel does not exist', status_code=404)

    def test_header_forms_get_a_csrf_token(self):
        response = self.client.get('/no/such/page/')

        self.assertContains(response, 'name="csrfmiddlewaretoken"', status_code=404)

    def test_anonymous_user_gets_it_too(self):
        self.client.logout()
        with pick(1):
            response = self.client.get('/no/such/page/')

        self.assertContains(response, '404 - Beyond the sight of Orthanc', status_code=404)

    def test_translated_in_french(self):
        with pick(0):
            response = self.client.get('/no/such/page/', HTTP_ACCEPT_LANGUAGE='fr')

        self.assertContains(response, 'Page introuvable', status_code=404)
        self.assertContains(response, '404 - Ce tunnel n&#x27;existe pas', status_code=404)
        self.assertContains(response, 'Retourner au centre de commandement', status_code=404)

    def test_translated_in_german(self):
        with pick(3):
            response = self.client.get('/no/such/page/', HTTP_ACCEPT_LANGUAGE='de')

        self.assertContains(response, '404 - Spur verloren', status_code=404)
        self.assertContains(response, 'Zurück zu den Toren Isengards', status_code=404)
