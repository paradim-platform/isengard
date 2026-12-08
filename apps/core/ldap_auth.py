"""Sign-in against an LDAP directory (config/settings/prod_ldap.py): the username or email and password typed on the
login page, checked by the directory.

The service account (``LDAP['BIND_DN']``) finds the user's entry with ``USER_FILTER`` under ``USER_SEARCH_BASE``; a second
connection binds as that entry with the password typed. Isengard never sees nor keeps the directory's passwords otherwise: the
Django account, named after ``USERNAME_ATTRIBUTE`` in lower case, is made at the first sign-in without a password, and its email
and names follow the entry at each sign-in. Every connection runs over TLS (LDAPS, or StartTLS before the bind) and checks the
directory's certificate and name.
"""

import logging
import ssl

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from ldap3 import FIRST, NONE, SIMPLE, SUBTREE, Connection, Server, ServerPool, Tls
from ldap3.core.exceptions import LDAPException, LDAPStartTLSError
from ldap3.utils.conv import escape_filter_chars

logger = logging.getLogger(__name__)

# The directory's transitive membership rule: a member of a group nested in REQUIRE_GROUP, at any depth, is a member too.
IN_CHAIN = '1.2.840.113556.1.4.1941'
# Read from the entry at each sign-in.
EMAIL, FIRST_NAME, LAST_NAME = 'mail', 'givenName', 'sn'


def user_filter(login: str) -> str:
    """The search filter for a login, its filter characters escaped: unescaped, ``*`` would match every entry."""
    config = settings.LDAP
    search = config['USER_FILTER'].replace('{login}', escape_filter_chars(login))
    if group := config['REQUIRE_GROUP']:
        search = f'(&{search}(memberOf:{IN_CHAIN}:={escape_filter_chars(group)}))'
    return search


def _connection(user: str | None = None, password: str | None = None) -> Connection:
    """A connection to the directory's servers, tried in turn, not opened yet. The tests replace it with ldap3's mock."""
    config = settings.LDAP
    # The certificate must chain to CA_BUNDLE_PATH (else the system's CAs) and name the server.
    tls = Tls(validate=ssl.CERT_REQUIRED, ca_certs_file=config['CA_BUNDLE_PATH'])
    # get_info=NONE: no schema read at each connection, the entries' values come as lists of strings.
    servers = [Server(uri, tls=tls, get_info=NONE, connect_timeout=config['TIMEOUT']) for uri in config['SERVER_URIS']]
    # active=1: one round of the servers, then the sign-in fails; True would retry them for good.
    pool = ServerPool(servers, FIRST, active=1)
    # auto_referrals off: a search from the domain's root returns referrals to other partitions, which aren't users.
    return Connection(pool, user=user, password=password, authentication=SIMPLE if user else None, auto_referrals=False, read_only=True, receive_timeout=config['TIMEOUT'])


def _bind(user: str | None, password: str | None) -> Connection | None:
    """A connection bound as ``user`` (anonymous without one), or None when the directory refuses the password."""
    connection = _connection(user, password)
    connection.open()
    # start_tls() answers False, without raising, when the server refuses it: the bind would then send the password in clear.
    if settings.LDAP['START_TLS'] and not connection.start_tls():
        connection.unbind()
        raise LDAPStartTLSError(f'the directory refused StartTLS: {connection.result}')
    if connection.bind():
        return connection
    connection.unbind()
    return None


def _first(value) -> str:
    """An attribute's value as one string: the first of a list, '' when missing."""
    if isinstance(value, (list, tuple)):
        value = value[0] if value else ''
    return str(value or '')


def find_entry(login: str) -> tuple[str, dict] | None:
    """The DN and the attributes of the one entry the login names; None for none, or for more than one."""
    config = settings.LDAP
    service = _bind(config['BIND_DN'] or None, config['BIND_PASSWORD'] or None)
    if service is None:
        logger.error('The LDAP directory refused the service account %s', config['BIND_DN'] or '(anonymous)')
        return None
    try:
        attributes = [config['USERNAME_ATTRIBUTE'], EMAIL, FIRST_NAME, LAST_NAME]
        service.search(config['USER_SEARCH_BASE'], user_filter(login), SUBTREE, attributes=attributes, size_limit=2)
        entries = [entry for entry in service.response or [] if entry.get('type') == 'searchResEntry']
    finally:
        service.unbind()
    if len(entries) > 1:
        logger.warning('LDAP sign-in refused: %d entries match the login %r', len(entries), login)
    return (entries[0]['dn'], entries[0]['attributes']) if len(entries) == 1 else None


class LdapBackend(ModelBackend):
    """Authenticates with the directory; sessions and permissions are ModelBackend's."""

    def authenticate(self, request, username=None, password=None, email=None, **kwargs):
        # allauth passes a login with an @ as email=, the admin's form as username=.
        login = (username or email or '').strip()
        # A simple bind with an empty password is an anonymous bind, which many directories accept: never a sign-in.
        if not login or not password:
            return None
        try:
            found = find_entry(login)
            if found is None:
                return None
            dn, attributes = found
            connection = _bind(dn, password)
        except LDAPException as error:
            logger.error('LDAP sign-in failed for %r: %s: %s', login, type(error).__name__, error)
            return None
        if connection is None:
            return None
        connection.unbind()
        user = self._user(attributes)
        return user if user is not None and self.user_can_authenticate(user) else None

    async def aauthenticate(self, request, **kwargs):
        """``ModelBackend.aauthenticate`` would check a local password instead of the directory."""
        return await sync_to_async(self.authenticate)(request, **kwargs)

    def _user(self, attributes: dict):
        """The Django account of a directory entry, made at the first sign-in, its email and names refreshed."""
        username = _first(attributes.get(settings.LDAP['USERNAME_ATTRIBUTE'])).lower()
        if not username:
            return None
        fields = {'email': _first(attributes.get(EMAIL)), 'first_name': _first(attributes.get(FIRST_NAME))[:150], 'last_name': _first(attributes.get(LAST_NAME))[:150]}
        user, created = get_user_model().objects.get_or_create(username=username, defaults=fields)
        if created:
            user.set_unusable_password()
            user.save(update_fields=['password'])
            return user
        # An account with a local password is a local one (createsuperuser, the admin site, or a directory user who set a
        # password on /accounts/password/set/): signing it in with a directory password would hand it to whoever holds the
        # directory account of the same name. An administrator turns it into a directory account by removing its password.
        if user.has_usable_password():
            logger.warning('LDAP sign-in refused: %r is a local account, with a password of its own', username)
            return None
        if changed := [name for name, value in fields.items() if getattr(user, name) != value]:
            for name in changed:
                setattr(user, name, fields[name])
            user.save(update_fields=changed)
        return user
