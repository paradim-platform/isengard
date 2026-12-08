from http import HTTPStatus

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse


class TestUserLogin(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(
            username='testuser',
            email='test@example.com',
            password='password123',
        )

    def test_user_can_login_with_username(self):
        response = self.client.post(
            reverse('account_login'),
            {
                'login': 'testuser',
                'password': 'password123',
            },
        )

        self.assertEqual(response.status_code, HTTPStatus.FOUND)
        self.assertRedirects(response, '/', fetch_redirect_response=False)

    def test_user_cannot_login_with_wrong_password(self):
        response = self.client.post(
            reverse('account_login'),
            {
                'login': 'testuser',
                'password': 'wrong-password',
            },
        )

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertContains(response, 'password', status_code=HTTPStatus.OK)
