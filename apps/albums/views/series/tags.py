"""The tags explorer of a study: every DICOM tag of the instances of its series, nested sequences and private tags included.

The page lists the series of the study the album shows (or those picked on the album page); its script then asks for the
instances of one series at a time (``series_tag_instances``), and for the header of one instance at a time
(``instance_tags``), read from Orthanc without the pixel data (``apps.core.services.dicom_header``).
"""

from collections.abc import Callable
from urllib.parse import urlencode

from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils.translation import gettext, ngettext

from apps.albums.services.access import get_album_for, scoped_series, scoped_study, series_scope
from apps.core.models.series import Series
from apps.core.models.study import Study
from apps.core.services import dicom_header, orthanc

# Placeholders of the series and instance IDs in the URLs handed to the page's script.
_SERIES_ID = '__series__'
_INSTANCE_ID = '__instance__'


async def study_tags(request: HttpRequest, album_id: str, study_id: str) -> HttpResponse:
    """The tags explorer page of a study of the album: all its series, or only those of the ``series`` parameters.

    ``own=1`` (the own series filter of the album page) leaves out the series a sub-album inherits from its parents.
    """
    user = await request.auser()
    album = await get_album_for(user, album_id)
    study = await scoped_study(user, album, study_id)

    if requested := request.GET.getlist('series'):
        series = await scoped_series(user, album, orthanc_ids=requested)
        if any(s.study_id != study.pk for s in series):
            raise Http404('At least one of the requested series is not part of this study.')
    else:
        series = [s async for s in (await series_scope(user, album, inherited=request.GET.get('own') != '1')).filter(study=study)]
    # In the order of the series of the study on the album page.
    series.sort(key=lambda s: (s.modality, s.description, s.orthanc_id))

    context = {
        'album': album,
        'study': study,
        'explorer': {
            'series': [{'id': s.orthanc_id, 'label': _series_label(s)} for s in series],
            'instancesUrl': reverse('series_tag_instances', args=[album.album_id, _SERIES_ID]),
            'instanceUrl': reverse('instance_tags', args=[album.album_id, _SERIES_ID, _INSTANCE_ID]),
            'seriesPlaceholder': _SERIES_ID,
            'instancePlaceholder': _INSTANCE_ID,
            'strings': _strings(),
        },
    }
    return TemplateResponse(request, 'series_tags.html', context)


async def series_tags(request: HttpRequest, album_id: str, series_id: str) -> HttpResponseRedirect:
    """The former tags explorer of a single series: its study's, restricted to this series."""
    user = await request.auser()
    album = await get_album_for(user, album_id)
    [series] = await scoped_series(user, album, orthanc_ids=[series_id])
    study = await Study.objects.aget(pk=series.study_id)
    query = urlencode({'series': series.orthanc_id} | ({'instance': request.GET['instance']} if 'instance' in request.GET else {}))
    return HttpResponseRedirect(f'{reverse("study_tags", args=[album.album_id, study.orthanc_id])}?{query}')


async def series_tag_instances(request: HttpRequest, album_id: str, series_id: str) -> JsonResponse:
    """The instances of a series of the album, by InstanceNumber, as JSON for the tags explorer."""
    user = await request.auser()
    album = await get_album_for(user, album_id)
    [series] = await scoped_series(user, album, orthanc_ids=[series_id])

    instances = sorted(await orthanc.series_instances(series.orthanc_id), key=_instance_order)
    response = JsonResponse({'instances': [{'id': instance['ID'], 'label': _instance_label(instance, n)} for n, instance in enumerate(instances, start=1)]})
    response['Cache-Control'] = 'private, no-store'
    return response


async def instance_tags(request: HttpRequest, album_id: str, series_id: str, instance_id: str) -> JsonResponse:
    """The header of an instance of the series, as JSON for the tags explorer."""
    user = await request.auser()
    album = await get_album_for(user, album_id)
    [series] = await scoped_series(user, album, orthanc_ids=[series_id])
    # The instance is looked up among those of this series only: never one of another series (another album's).
    if not await orthanc.series_has_instance(series.orthanc_id, instance_id):
        raise Http404('Instance not found in this series.')

    header = await dicom_header.read_instance_header(instance_id)
    response = JsonResponse(header)
    response['Cache-Control'] = 'private, no-store'
    return response


def _series_label(series: Series) -> str:
    return f'{series.modality or "—"} · {series.description or gettext("No description")}'


def _instance_order(instance: dict) -> tuple[int, str]:
    """By InstanceNumber, the instances without one last."""
    number = instance.get('MainDicomTags', {}).get('InstanceNumber', '')
    try:
        return int(str(number).strip()), instance['ID']
    except ValueError:
        return 2**63, instance['ID']


def _instance_label(instance: dict, position: int) -> str:
    number = str(instance.get('MainDicomTags', {}).get('InstanceNumber', '')).strip()
    return gettext('Instance %(number)s') % {'number': number} if number else f'#{position}'


def _plural(translate: Callable[[int], str]) -> dict[str, str]:
    """Both forms of a counted string, for Intl.PluralRules in the script: fr and de have two (gettext's n > 1, n != 1)."""
    return {'one': translate(1), 'other': translate(2)}


def _strings() -> dict:
    """The texts of albums/series_tags.js, in the language of the request. ``%(name)s`` placeholders are filled by the script.

    The DICOM dictionary (keywords, names, VR names) and the parser's messages about the file stay in English.
    """
    return {
        'pageTitle': gettext('%(instance)s – DICOM tags – Isengard'),
        'noInstance': gettext('No instance'),
        'seriesWithoutInstance': gettext('This series has no instance.'),
        'orthancUnavailable': gettext('The DICOM server is temporarily unavailable. Please try again in a few moments.'),
        'loadFailed': gettext('The header could not be loaded (HTTP %(status)s).'),
        'reading': gettext('Reading %(instance)s…'),
        'loading': gettext('Loading…'),
        'notLoaded': gettext('Not loaded'),
        'noMatch': gettext('No matching tags'),
        'filterShortcut': gettext('Ctrl F'),
        'keyword': gettext('Keyword'),
        'name': gettext('Name'),
        'file': gettext('File'),
        'transferSyntax': gettext('Transfer Syntax'),
        'modality': gettext('Modality'),
        'sopClass': gettext('SOP Class'),
        'patient': gettext('Patient'),
        'studyDate': gettext('Study date'),
        'charset': gettext('Charset'),
        'detected': gettext('(detected)'),
        'parsingStopped': gettext('Parsing stopped:'),
        'expand': gettext('Expand'),
        'collapse': gettext('Collapse'),
        'item': gettext('Item %(number)s'),
        'empty': gettext('(empty)'),
        'unknown': gettext('Unknown'),
        'unknownTag': gettext('Unknown tag'),
        'retiredName': gettext('%(name)s (retired)'),
        'retired': gettext('Retired'),
        'private': gettext('Private'),
        'pixelDataSummary': gettext('%(size)s (not loaded)'),
        'encapsulated': gettext('Encapsulated'),
        'moreValues': gettext('… (%(count)s values)'),
        'vrEncoded': gettext('%(vr)s (%(name)s): encoded as %(encoded)s in the file, interpreted using the dictionary'),
        'vrImplicit': gettext('%(vr)s (%(name)s): implicit VR, from the dictionary'),
        'vrEncodedDetails': gettext('%(vr)s – %(name)s (encoded as %(encoded)s, interpreted with the dictionary VR)'),
        'vrExplicitDetails': gettext('%(vr)s – %(name)s (explicit)'),
        'vrImplicitDetails': gettext('%(vr)s – %(name)s (implicit, from the dictionary)'),
        'undefinedLength': gettext('Undefined (delimited)'),
        'definedLength': gettext('Defined'),
        'selectTag': gettext('Select a tag to see its details.'),
        'hintMove': gettext('move'),
        'hintToggle': gettext('collapse / expand'),
        'hintOr': gettext('or'),
        'hintFilter': gettext('filter'),
        'hintCopy': gettext('copy value'),
        'hintInstances': gettext('previous / next instance'),
        'hintSeries': gettext('previous / next series'),
        'itemOf': gettext('of %(count)s'),
        'itemIn': gettext('in %(sequence)s'),
        'itemSection': gettext('Item'),
        'elements': gettext('Elements'),
        'length': gettext('Length'),
        'offset': gettext('Offset'),
        'path': gettext('Path'),
        'value': gettext('Value'),
        'element': gettext('Element'),
        'vr': gettext('VR'),
        'vm': gettext('VM'),
        'vmDictionary': gettext('%(vm)s (dictionary: %(dictionary)s)'),
        'creator': gettext('Creator'),
        'encapsulatedPixelData': gettext('Encapsulated (compressed) pixel data, not loaded.'),
        'nativePixelData': gettext('Native pixel data, not loaded.'),
        'copy': gettext('Copy'),
        'copied': gettext('Copied!'),
        'copyTitle': gettext('Copy to clipboard'),
        'clickToCopy': gettext('Click to copy'),
        'firstValues': gettext('Showing the first %(shown)s of %(count)s values.'),
        'shownAsText': gettext('Shown as text: the VR is unknown (UN) and the bytes are printable.'),
        'firstBytes': gettext('Showing the first %(shown)s of %(total)s.'),
        'bytes': _plural(lambda n: ngettext('%(count)s byte', '%(count)s bytes', n)),
        'items': _plural(lambda n: ngettext('%(count)s item', '%(count)s items', n)),
        'elementsCount': _plural(lambda n: ngettext('%(count)s element', '%(count)s elements', n)),
        'topLevelElements': _plural(lambda n: ngettext('%(count)s top-level element', '%(count)s top-level elements', n)),
        'matches': _plural(lambda n: ngettext('%(count)s match', '%(count)s matches', n)),
        'warnings': _plural(lambda n: ngettext('%(count)s warning', '%(count)s warnings', n)),
        'values': _plural(lambda n: ngettext('%(count)s value', '%(count)s values', n)),
    }
