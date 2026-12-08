"""SEC-10 (#91): a DICOMweb token never grants more than its creator can still do."""

import hashlib

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from apps.albums.models import Album, AlbumMembership, Project, Token

User = get_user_model()

READ_TOKEN = 'creator-check-read'
WRITE_TOKEN = 'creator-check-write'
GROUP_TOKEN = 'creator-check-group'
NO_TOKEN_RIGHTS_TOKEN = 'creator-check-no-token-rights'

EMPTY_SEARCH = 204  # QIDO answers a search without results with 204 No Content


def _token(raw: str, album: Album, creator, can_write: bool = False) -> Token:
    return Token.objects.create(
        hash_token=hashlib.sha256(raw.encode()).hexdigest(),
        description=raw,
        album=album,
        created_by=creator,
        can_read=True,
        can_write=can_write,
    )


class TestTokenCreatorAccess(TestCase):
    @classmethod
    def setUpTestData(cls):
        project = Project.objects.create(name='Token Project')
        cls.album = Album.objects.create(name='Album', category='acquisition', project=project)

        cls.creator = User.objects.create_user(username='creator', password='x')
        cls.membership = AlbumMembership.objects.create(album=cls.album, user=cls.creator, can_create_token=True, can_upload=True, can_download=True)
        _token(READ_TOKEN, cls.album, cls.creator)
        _token(WRITE_TOKEN, cls.album, cls.creator, can_write=True)

        # Holds their rights through a group only.
        cls.group = Group.objects.create(name='token-creators')
        cls.group_member = User.objects.create_user(username='group_member', password='x')
        cls.group_member.groups.add(cls.group)
        AlbumMembership.objects.create(album=cls.album, group=cls.group, can_create_token=True, can_download=True)
        _token(GROUP_TOKEN, cls.album, cls.group_member)

        # Created while they held can_create_token, which they have since lost.
        former = User.objects.create_user(username='former', password='x')
        AlbumMembership.objects.create(album=cls.album, user=former, can_download=True)
        _token(NO_TOKEN_RIGHTS_TOKEN, cls.album, former)

    def _search(self, token: str):
        # QIDO on an album without studies answers from the database alone: Orthanc is never called.
        return self.client.get(reverse('dicomweb-studies'), HTTP_AUTHORIZATION=f'Bearer {token}', HTTP_ACCEPT='application/dicom+json')

    def _store(self, token: str):
        # STOW with an empty multipart body: once authenticated it is refused with a 400, before anything reaches Orthanc.
        return self.client.post(
            reverse('dicomweb-studies'),
            data=b'--B--\r\n',
            content_type='multipart/related; type="application/dicom"; boundary=B',
            HTTP_AUTHORIZATION=f'Bearer {token}',
        )

    def test_tokens_work_while_their_creator_has_access(self):
        self.assertEqual(self._search(READ_TOKEN).status_code, EMPTY_SEARCH)
        self.assertEqual(self._store(WRITE_TOKEN).status_code, 400)

    def test_token_of_a_member_without_token_rights_works(self):
        self.assertEqual(self._search(NO_TOKEN_RIGHTS_TOKEN).status_code, EMPTY_SEARCH)

    def test_tokens_stop_working_when_their_creator_is_removed_from_the_album(self):
        self.membership.delete()

        self.assertEqual(self._search(READ_TOKEN).status_code, 401)
        self.assertEqual(self._store(WRITE_TOKEN).status_code, 401)

    def test_token_stops_working_when_its_creator_leaves_the_group_granting_access(self):
        self.assertEqual(self._search(GROUP_TOKEN).status_code, EMPTY_SEARCH)

        self.group_member.groups.remove(self.group)

        self.assertEqual(self._search(GROUP_TOKEN).status_code, 401)

    def test_tokens_stop_working_when_their_creator_is_deactivated(self):
        self.creator.is_active = False
        self.creator.save()

        self.assertEqual(self._search(READ_TOKEN).status_code, 401)

    def test_write_token_stops_working_when_its_creator_can_no_longer_upload(self):
        self.membership.can_upload = False
        self.membership.save()

        self.assertEqual(self._store(WRITE_TOKEN).status_code, 401)
        self.assertEqual(self._search(WRITE_TOKEN).status_code, EMPTY_SEARCH)
