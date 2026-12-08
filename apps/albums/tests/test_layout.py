"""Page layout shared by every view (theme/templates/base.html): the header folds into a menu on narrow screens."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

User = get_user_model()


class TestHeaderMenu(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='reader', password='pw', email='reader@example.org')
        self.client.force_login(self.user)

    def test_the_menu_button_controls_the_header_items(self):
        response = self.client.get(reverse('list_projects'))

        self.assertContains(response, 'id="header-menu-toggle"')
        self.assertContains(response, 'aria-controls="header-menu" aria-expanded="false"', html=False)
        self.assertContains(response, 'id="header-menu"')

    def test_the_language_picker_is_rendered_once(self):
        """The menu is the same markup on every screen size: the picker's ids must stay unique."""
        response = self.client.get(reverse('list_projects'))

        self.assertContains(response, 'id="language-switcher"', count=1)
        self.assertContains(response, 'id="language-select"', count=1)

    def test_the_menu_button_is_translated(self):
        response = self.client.get(reverse('list_projects'), headers={'accept-language': 'de'})

        self.assertContains(response, 'aria-label="Menü"', html=False)

    def test_an_anonymous_visitor_gets_no_menu_button(self):
        self.client.logout()

        response = self.client.get(reverse('account_login'))

        self.assertNotContains(response, 'header-menu-toggle')


class TestHeaderAdminLink(TestCase):
    """The header links to the Django admin for whoever may open it: the test of AdminSite.has_permission (active and staff)."""

    def page(self, user, **headers):
        self.client.force_login(user)
        return self.client.get(reverse('list_projects'), headers=headers)

    def opens_the_admin(self, user):
        self.client.force_login(user)
        return self.client.get(reverse('admin:index')).status_code == 200

    def test_a_staff_member_gets_the_link(self):
        staff = User.objects.create_user(username='staff', password='pw', is_staff=True)

        response = self.page(staff)

        self.assertContains(response, f'href="{reverse("admin:index")}" id="header-admin-link"', count=1, html=False)

    def test_a_superuser_gets_the_link(self):
        response = self.page(User.objects.create_superuser(username='root', password='pw', email='root@example.org'))

        self.assertContains(response, 'id="header-admin-link"', count=1)

    def test_a_user_who_is_not_staff_does_not(self):
        response = self.page(User.objects.create_user(username='reader', password='pw'))

        self.assertNotContains(response, 'id="header-admin-link"')
        self.assertNotContains(response, reverse('admin:index'))

    def test_the_link_is_shown_exactly_to_those_the_admin_lets_in(self):
        """A superuser who is not staff is refused by the admin: no link either."""
        profiles = {
            'reader': User.objects.create_user(username='reader', password='pw'),
            'staff': User.objects.create_user(username='staff', password='pw', is_staff=True),
            'superuser not staff': User.objects.create_user(username='boss', password='pw', is_superuser=True),
            'superuser': User.objects.create_superuser(username='root', password='pw', email='root@example.org'),
        }
        for profile, user in profiles.items():
            with self.subTest(profile):
                shown = 'id="header-admin-link"' in self.page(user).content.decode()
                self.assertEqual(shown, self.opens_the_admin(user))

    def test_the_link_sits_between_the_tokens_and_the_name(self):
        staff = User.objects.create_user(username='staff', password='pw', is_staff=True, first_name='Ada', last_name='Lovelace')

        content = self.page(staff).content.decode()

        # The second "Ada Lovelace": the first one is the name of the folded menu, shown below lg only.
        name = content.index('Ada Lovelace', content.index('Ada Lovelace') + 1)
        self.assertLess(content.index(reverse('profile_tokens')), content.index('id="header-admin-link"'))
        self.assertLess(content.index('id="header-admin-link"'), name)

    def test_the_link_keeps_its_short_label_in_every_language(self):
        """Not the "Administration" of the albums table's column, which shares the msgid "Admin"."""
        staff = User.objects.create_user(username='staff', password='pw', is_staff=True)
        for language in ('en', 'fr', 'de'):
            with self.subTest(language):
                response = self.page(staff, **{'accept-language': language})
                link = response.content.decode().split('id="header-admin-link"', 1)[1].split('</a>', 1)[0]
                self.assertEqual(link.rsplit('</svg>', 1)[1].strip(), 'Admin')
