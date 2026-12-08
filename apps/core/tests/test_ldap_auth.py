"""apps.core.ldap_auth.LdapBackend: the login page's username or email and password, checked by an LDAP directory
(config/settings/prod_ldap.py).

The directory is ldap3's in-memory mock (MOCK_SYNC), in place of apps.core.ldap_auth._connection. It doesn't implement the
transitive membership rule of LDAP['REQUIRE_GROUP']: the filter that carries it is checked as a string here, the rule itself
against a real directory.
"""

import logging
import ssl
import tempfile
from http import HTTPStatus
from unittest import mock

from asgiref.sync import async_to_sync
from django.contrib.auth import BACKEND_SESSION_KEY, SESSION_KEY, aauthenticate, authenticate
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse
from ldap3 import MOCK_SYNC, MODIFY_REPLACE, Connection, Server
from ldap3.core.exceptions import LDAPSocketOpenError

from apps.core import ldap_auth

BACKEND = 'apps.core.ldap_auth.LdapBackend'
BASE = 'DC=example,DC=test'
SERVICE_DN = f'CN=svc-isengard,OU=Services,{BASE}'
SERVICE_PASSWORD = 'service-password'
JANE_DN = f'CN=Jane Doe,OU=People,{BASE}'
JANE_PASSWORD = 'jane-directory-password'
# config/settings/prod_ldap.py's default.
USER_FILTER = '(&(objectCategory=person)(objectClass=user)(|(sAMAccountName={login})(userPrincipalName={login})(mail={login})))'

LDAP = {
    'SERVER_URIS': ['ldaps://dc1.example.test'],
    'START_TLS': False,
    'CA_BUNDLE_PATH': None,
    'BIND_DN': SERVICE_DN,
    'BIND_PASSWORD': SERVICE_PASSWORD,
    'USER_SEARCH_BASE': BASE,
    'USER_FILTER': USER_FILTER,
    'USERNAME_ATTRIBUTE': 'sAMAccountName',
    'REQUIRE_GROUP': '',
    'TIMEOUT': 5,
}


def _person(account: str, given: str, surname: str, password: str, **attributes) -> dict:
    return {
        'objectClass': ['top', 'person', 'organizationalPerson', 'user'],
        'objectCategory': 'person',
        'sAMAccountName': account,
        'givenName': given,
        'sn': surname,
        'userPassword': password,
        **attributes,
    }


@override_settings(AUTHENTICATION_BACKENDS=[BACKEND], LDAP=LDAP)
class LdapTestCase(TestCase):
    def setUp(self):
        self.directory = Server('directory.test')
        seed = Connection(self.directory, client_strategy=MOCK_SYNC)
        seed.strategy.add_entry(SERVICE_DN, {'objectClass': ['top', 'user'], 'userPassword': SERVICE_PASSWORD})
        seed.strategy.add_entry(JANE_DN, _person('JDoe', 'Jane', 'Doe', JANE_PASSWORD, userPrincipalName='jdoe@example.test', mail='jane.doe@example.test'))
        computer = {'objectClass': ['top', 'user', 'computer'], 'objectCategory': 'computer', 'sAMAccountName': 'ws01$', 'userPassword': 'x'}
        seed.strategy.add_entry(f'CN=Workstation,OU=Computers,{BASE}', computer)
        self.seed = seed
        self.connections = mock.patch.object(ldap_auth, '_connection', side_effect=self._connection)
        self.connect = self.connections.start()
        self.addCleanup(self.connections.stop)

    def _connection(self, user=None, password=None):
        return Connection(self.directory, user=user, password=password, client_strategy=MOCK_SYNC)


class TestSignIn(LdapTestCase):
    def test_a_directory_user_signs_in_by_account_name(self):
        user = authenticate(username='jdoe', password=JANE_PASSWORD)

        self.assertIsNotNone(user)
        self.assertEqual((user.username, user.email, user.first_name, user.last_name), ('jdoe', 'jane.doe@example.test', 'Jane', 'Doe'))
        self.assertFalse(user.has_usable_password())

    def test_the_email_form_of_the_login_finds_the_same_user(self):
        """allauth passes a login with an @ as email=: the user principal name and the mail both find the entry."""
        first = authenticate(email='jdoe@example.test', password=JANE_PASSWORD)
        second = authenticate(email='jane.doe@example.test', password=JANE_PASSWORD)

        self.assertEqual(first.pk, second.pk)
        self.assertEqual(User.objects.count(), 1)

    def test_names_and_email_follow_the_directory_at_each_sign_in(self):
        authenticate(username='jdoe', password=JANE_PASSWORD)
        self.seed.bind()
        self.seed.modify(JANE_DN, {'sn': [(MODIFY_REPLACE, ['Doe-Martin'])], 'mail': [(MODIFY_REPLACE, ['jane.doe-martin@example.test'])]})

        user = authenticate(username='jdoe', password=JANE_PASSWORD)

        self.assertEqual((user.last_name, user.email), ('Doe-Martin', 'jane.doe-martin@example.test'))
        self.assertEqual(User.objects.count(), 1)

    def test_async_sign_in_goes_through_the_directory(self):
        """ModelBackend's own aauthenticate checks the local password: the backend replaces it too."""
        user = async_to_sync(aauthenticate)(username='jdoe', password=JANE_PASSWORD)

        self.assertEqual(user.username, 'jdoe')

    def test_the_login_page_opens_a_session(self):
        response = self.client.post(reverse('account_login'), {'login': 'jdoe@example.test', 'password': JANE_PASSWORD})

        self.assertEqual(response.status_code, HTTPStatus.FOUND)
        self.assertEqual(self.client.session[SESSION_KEY], str(User.objects.get(username='jdoe').pk))
        self.assertEqual(self.client.session[BACKEND_SESSION_KEY], BACKEND)


class TestRefusals(LdapTestCase):
    def test_wrong_password(self):
        self.assertIsNone(authenticate(username='jdoe', password='not-the-password'))
        self.assertFalse(User.objects.exists())

    def test_empty_password_never_reaches_the_directory(self):
        """A simple bind with an empty password is an anonymous bind, which many directories accept."""
        self.assertIsNone(authenticate(username='jdoe', password=''))
        self.assertIsNone(authenticate(username='', password=JANE_PASSWORD))
        self.connect.assert_not_called()

    def test_unknown_login(self):
        self.assertIsNone(authenticate(username='nobody', password=JANE_PASSWORD))

    def test_filter_characters_in_the_login_are_escaped(self):
        """Unescaped, * would match every account, and the first entry's password would be tried."""
        for login in ('*', 'j*', 'jdoe)(sAMAccountName=*', '*)(|(objectClass=*'):
            with self.subTest(login):
                self.assertIsNone(authenticate(username=login, password=JANE_PASSWORD))

    def test_entries_other_than_people_are_not_users(self):
        self.assertIsNone(authenticate(username='ws01$', password='x'))

    def test_an_ambiguous_login_is_refused(self):
        self.seed.strategy.add_entry(f'CN=Jane Doe 2,OU=People,{BASE}', _person('JDoe2', 'Jane', 'Doe', 'other', mail='jane.doe@example.test'))

        self.assertIsNone(authenticate(email='jane.doe@example.test', password=JANE_PASSWORD))

    def test_a_local_account_is_never_signed_in_by_the_directory(self):
        """createsuperuser's admin, or any account with a local password: the directory account of the same name doesn't get it."""
        local = User.objects.create_superuser(username='jdoe', password='local-password')

        with self.assertLogs('apps.core.ldap_auth', logging.WARNING):
            self.assertIsNone(authenticate(username='jdoe', password=JANE_PASSWORD))
        local.refresh_from_db()
        self.assertTrue(local.check_password('local-password'))
        self.assertEqual(local.email, '')

    def test_an_inactive_account_is_refused(self):
        authenticate(username='jdoe', password=JANE_PASSWORD)
        User.objects.filter(username='jdoe').update(is_active=False)

        self.assertIsNone(authenticate(username='jdoe', password=JANE_PASSWORD))

    @override_settings(LDAP={**LDAP, 'BIND_PASSWORD': 'wrong'})
    def test_a_refused_service_account_is_logged(self):
        with self.assertLogs('apps.core.ldap_auth', logging.ERROR) as logs:
            self.assertIsNone(authenticate(username='jdoe', password=JANE_PASSWORD))
        self.assertIn(SERVICE_DN, logs.output[0])
        self.assertNotIn('wrong', logs.output[0])

    def test_an_unreachable_directory_is_logged(self):
        self.connect.side_effect = LDAPSocketOpenError('unable to open socket')

        with self.assertLogs('apps.core.ldap_auth', logging.ERROR) as logs:
            self.assertIsNone(authenticate(username='jdoe', password=JANE_PASSWORD))
        self.assertNotIn(JANE_PASSWORD, '\n'.join(logs.output))


class TestFilter(LdapTestCase):
    def test_default_filter(self):
        self.assertEqual(
            ldap_auth.user_filter('jdoe'),
            '(&(objectCategory=person)(objectClass=user)(|(sAMAccountName=jdoe)(userPrincipalName=jdoe)(mail=jdoe)))',
        )

    @override_settings(LDAP={**LDAP, 'REQUIRE_GROUP': 'CN=Isengard (users),OU=Groups,DC=example,DC=test'})
    def test_the_required_group_counts_nested_members(self):
        self.assertEqual(
            ldap_auth.user_filter('jdoe'),
            '(&(&(objectCategory=person)(objectClass=user)(|(sAMAccountName=jdoe)(userPrincipalName=jdoe)(mail=jdoe)))'
            '(memberOf:1.2.840.113556.1.4.1941:=CN=Isengard \\28users\\29,OU=Groups,DC=example,DC=test))',
        )

    @override_settings(LDAP={**LDAP, 'REQUIRE_GROUP': f'CN=Isengard,OU=Groups,{BASE}'})
    def test_outside_the_required_group_no_entry_is_found(self):
        self.assertIsNone(authenticate(username='jdoe', password=JANE_PASSWORD))


@override_settings(AUTHENTICATION_BACKENDS=[BACKEND])
class TestConnection(TestCase):
    """The real connection, not opened: TLS with certificate checks, to each server in turn."""

    def test_ldaps_servers_are_verified(self):
        with tempfile.NamedTemporaryFile(suffix='.crt') as ca:
            uris = ['ldaps://dc1.example.test', 'ldaps://dc2.example.test:3269']
            with override_settings(LDAP={**LDAP, 'SERVER_URIS': uris, 'CA_BUNDLE_PATH': ca.name}):
                connection = ldap_auth._connection('CN=x', 'y')

        servers = connection.server_pool.servers
        self.assertEqual([(server.host, server.port, server.ssl) for server in servers], [('dc1.example.test', 636, True), ('dc2.example.test', 3269, True)])
        for server in servers:
            self.assertEqual(server.tls.validate, ssl.CERT_REQUIRED)
            self.assertEqual(server.tls.ca_certs_file, ca.name)
        self.assertFalse(connection.auto_referrals)
        self.assertTrue(connection.read_only)

    @override_settings(LDAP={**LDAP, 'SERVER_URIS': ['ldap://dc1.example.test'], 'START_TLS': True})
    def test_no_bind_in_clear_when_start_tls_fails(self):
        """ldap3's start_tls() answers False, without raising, when the server refuses it: the password must not follow in clear."""
        connection = mock.Mock(response=[], **{'start_tls.return_value': False, 'bind.return_value': True})

        with mock.patch.object(ldap_auth, '_connection', return_value=connection), self.assertLogs('apps.core.ldap_auth', logging.ERROR):
            self.assertIsNone(authenticate(username='jdoe', password=JANE_PASSWORD))
        connection.bind.assert_not_called()

    @override_settings(LDAP={**LDAP, 'SERVER_URIS': ['ldap://dc1.example.test'], 'START_TLS': True})
    def test_start_tls_servers_are_verified_too(self):
        (server,) = ldap_auth._connection().server_pool.servers

        self.assertEqual((server.port, server.ssl, server.tls.validate), (389, False, ssl.CERT_REQUIRED))
