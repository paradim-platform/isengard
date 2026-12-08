"""The page's confirmation dialog (partials/confirm_dialog.html, opened by post_form.js), in the Isengard theme rather than
the browser's window.confirm: revoking a DICOMweb or a personal API token asks there, with a title and a red button that
says what happens."""

import hashlib
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.albums.models import Album, AlbumMembership, Project, Token, UserToken

User = get_user_model()

POST_FORM_JS = Path(settings.BASE_DIR) / 'apps' / 'core' / 'static' / 'js' / 'post_form.js'


class ConfirmDialogTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='integrator', password='x')
        project = Project.objects.create(name='Lung screening')
        cls.album = Album.objects.create(name='Cohort', category='acquisition', project=project)
        AlbumMembership.objects.create(album=cls.album, user=cls.user, can_download=True, can_create_token=True)
        cls.dicomweb_token = Token.objects.create(hash_token='a' * 64, description='pipeline', album=cls.album, created_by=cls.user, can_read=True)
        cls.personal_token = UserToken.objects.create(hash_token=hashlib.sha256(b'personal').hexdigest(), name='laptop', user=cls.user)

    def setUp(self):
        self.client.force_login(self.user)


class TestTheDialog(ConfirmDialogTestCase):
    def test_every_page_of_a_signed_in_user_holds_the_dialog_before_the_script_that_opens_it(self):
        content = self.client.get(reverse('profile_dicomweb_tokens')).content.decode()

        self.assertIn('<dialog id="confirm-dialog"', content)
        for element_id in ('confirm-dialog-title', 'confirm-dialog-message', 'confirm-dialog-confirm'):
            self.assertIn(f'id="{element_id}"', content)
        self.assertLess(content.index('id="confirm-dialog"'), content.index('js/post_form.js'))

    def test_cancel_is_the_focused_button_so_that_enter_alone_never_confirms(self):
        content = self.client.get(reverse('profile_tokens')).content.decode()

        dialog = content[content.index('<dialog id="confirm-dialog"') : content.index('</dialog>', content.index('id="confirm-dialog"'))]
        self.assertIn('<button type="submit" value="cancel" autofocus class="btn-secondary">Cancel</button>', dialog)
        self.assertIn('value="confirm" id="confirm-dialog-confirm" class="btn-primary-red"', dialog)

    def test_an_anonymous_page_has_no_dialog(self):
        self.client.logout()

        self.assertNotContains(self.client.get(reverse('account_login')), 'confirm-dialog')

    def test_its_default_texts_are_translated(self):
        response = self.client.get(reverse('profile_tokens'), HTTP_ACCEPT_LANGUAGE='fr')

        self.assertContains(response, 'data-default-title="Veuillez confirmer"')
        self.assertContains(response, 'data-default-label="Confirmer"')
        self.assertContains(response, 'Annuler')


class TestTheScript(ConfirmDialogTestCase):
    """post_form.js is plain JavaScript, with no test runner in the project: these pin what it hangs on."""

    def test_asks_in_the_dialog_and_keeps_window_confirm_only_as_a_fallback(self):
        script = POST_FORM_JS.read_text()

        self.assertIn("document.getElementById('confirm-dialog')", script)
        self.assertIn('dialog.showModal()', script)
        self.assertIn('if (!dialog) return Promise.resolve(window.confirm(message))', script)
        self.assertEqual(script.count('window.confirm('), 1)

    def test_resubmits_with_the_clicked_button_once_confirmed(self):
        self.assertIn('form.requestSubmit(submitter)', POST_FORM_JS.read_text())

    def test_takes_the_title_and_label_from_the_button_or_its_nearest_ancestor(self):
        self.assertIn('element.closest(`[data-confirm-${name}]`)', POST_FORM_JS.read_text())

    def test_answers_the_hx_confirm_of_htmx_too(self):
        script = POST_FORM_JS.read_text()

        self.assertIn("addEventListener('htmx:confirm'", script)
        self.assertIn('event.detail.issueRequest(true)', script)


class TestTheTokenButtons(ConfirmDialogTestCase):
    def test_revoking_a_dicomweb_token_asks_in_the_dialog_with_its_title_and_label(self):
        response = self.client.get(reverse('profile_dicomweb_tokens'))

        self.assertContains(response, 'data-confirm="Revoke token pipeline of album Cohort? It stops working at once. This cannot be undone."')
        self.assertContains(response, 'data-confirm-title="Revoke token" data-confirm-label="Revoke"')

    def test_revoking_a_personal_api_token_asks_the_same_way(self):
        response = self.client.get(reverse('profile_tokens'))

        self.assertContains(response, 'data-confirm="Revoke token laptop? This cannot be undone."')
        self.assertContains(response, 'data-confirm-title="Revoke token" data-confirm-label="Revoke"')

    def test_the_title_and_label_are_translated(self):
        response = self.client.get(reverse('profile_dicomweb_tokens'), HTTP_ACCEPT_LANGUAGE='de')

        self.assertContains(response, 'data-confirm-title="Token widerrufen" data-confirm-label="Widerrufen"')


class TestTheListButtons(ConfirmDialogTestCase):
    """The rows of a list repeat their delete button: its title and label are set once, on the table, for the page budgets."""

    def test_deleting_an_album_asks_with_the_title_of_its_table(self):
        self.client.force_login(User.objects.create_superuser(username='root', password='x'))

        content = self.client.get(reverse('list_project_albums', args=[self.album.project_id])).content.decode()

        table = content[content.index('<table') : content.index('>', content.index('<table'))]
        self.assertIn('data-confirm-title="Delete album" data-confirm-label="Delete"', table)
        self.assertIn('data-confirm="Delete this album and all its sub-albums? This cannot be undone."', content)
        self.assertEqual(content.count('data-confirm-title='), 1)

    def test_deleting_a_project_asks_with_the_title_of_its_table_body(self):
        self.client.force_login(User.objects.create_superuser(username='root', password='x'))

        content = self.client.get(reverse('list_projects')).content.decode()

        self.assertIn('<tbody id="projects-tbody" class="divide-y divide-white/10" data-confirm-title="Delete project" data-confirm-label="Delete">', content)
        self.assertIn('data-confirm="Delete this project and all its albums? This cannot be undone."', content)
        self.assertEqual(content.count('data-confirm-title='), 1)
