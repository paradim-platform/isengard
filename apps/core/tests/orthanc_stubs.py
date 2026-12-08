"""Stand-ins for the functions of apps.core.services.orthanc, for the tests of the views that call them."""

from collections.abc import Callable
from unittest.mock import AsyncMock


def studies_found(tags_of: Callable[[str], dict | None]):
    """A side effect for a mock of ``orthanc.studies_tags``, answering as Orthanc's find does: ``tags_of(orthanc_id)`` for each
    study asked for, but those it gives None for, which Orthanc no longer has."""

    async def studies_tags(studies):
        return {orthanc_id: tags for orthanc_id, _ in studies if (tags := tags_of(orthanc_id)) is not None}

    return studies_tags


def studies_asked(studies_tags: AsyncMock) -> list[str]:
    """The Orthanc IDs of the studies a mock of ``orthanc.studies_tags`` was asked for, call after call."""
    return [orthanc_id for call in studies_tags.await_args_list for orthanc_id, _ in call.args[0]]
