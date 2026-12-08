"""The header of a DICOM instance, as shown by the tags explorer of a series.

Only the beginning of the file is read from Orthanc: the download stops as soon as pydicom reaches the top-level pixel
data, so that an instance of hundreds of megabytes opens at once. Every element is described, nested sequences included:
its VR (and whether it comes from the dictionary), VM, length, offset in the file, private creator, values, and a hex
preview of binary values.

Orthanc's ``/instances/{id}/tags`` is not used: it has neither VR, length nor offset, and leaves binary values out.
"""

from io import BytesIO
from typing import Any

from asgiref.sync import sync_to_async
from pydicom.datadict import dictionary_description, dictionary_is_retired, dictionary_VM, keyword_for_tag, private_dictionary_description
from pydicom.dataelem import DataElement, RawDataElement
from pydicom.dataset import Dataset
from pydicom.errors import InvalidDicomError
from pydicom.filereader import read_partial
from pydicom.multival import MultiValue
from pydicom.tag import BaseTag, Tag
from pydicom.uid import UID, DeflatedExplicitVRLittleEndian

from apps.core.services import orthanc

# Above this size, the header is shown as read so far: a file without pixel data (a huge RT Structure Set, an SR…)
# is not held in memory whole.
MAX_HEADER_BYTES = 64 * 1024 * 1024
# Beyond these, the explorer shows the first ones and says how many there are.
MAX_ELEMENTS = 50_000
MAX_VALUES = 1_000
HEX_PREVIEW_BYTES = 256

_PIXEL_DATA_TAGS = frozenset({0x7FE00008, 0x7FE00009, 0x7FE00010})  # Float, Double Float and Pixel Data
_UNDEFINED_LENGTH = 0xFFFFFFFF
# Explicit VRs whose element header has a 4-byte length (PS3.5 7.1.2): the header is 12 bytes long instead of 8.
_LONG_HEADER_VRS = frozenset({'OB', 'OD', 'OF', 'OL', 'OV', 'OW', 'SQ', 'SV', 'UC', 'UN', 'UR', 'UT', 'UV'})
_FLOAT_VRS = frozenset({'FL', 'OF'})


async def read_instance_header(instance_orthanc_id: str) -> dict[str, Any]:
    """The File Meta Information and the data set of the instance, without its pixel data (see the module docstring).

    The file is parsed again each time the part downloaded has doubled, until the pixel data is reached: a header
    almost always fits in the first chunk.
    """
    stream = await orthanc.open_instance_file(instance_orthanc_id)
    chunks = stream.chunks()
    data = bytearray()
    next_attempt = 0
    try:
        async for chunk in chunks:
            data += chunk
            if len(data) >= MAX_HEADER_BYTES:
                return await _parse_in_thread(bytes(data), stream.size, complete=False, truncated=True)
            if len(data) >= next_attempt:
                header = await _parse_in_thread(bytes(data), stream.size, complete=False)
                if header is not None:
                    return header
                next_attempt = 2 * len(data)
    finally:
        await chunks.aclose()
        await stream.aclose()
    return await _parse_in_thread(bytes(data), stream.size or len(data), complete=True)


async def _parse_in_thread(data: bytes, file_size: int | None, *, complete: bool, truncated: bool = False) -> dict[str, Any] | None:
    # Decoding tens of thousands of elements is CPU work: off the event loop, and off the thread of the sync ORM calls.
    return await sync_to_async(parse_header, thread_sensitive=False)(data, file_size, complete=complete, truncated=truncated)


def parse_header(data: bytes, file_size: int | None = None, *, complete: bool = True, truncated: bool = False) -> dict[str, Any] | None:
    """Describe the header held in ``data``, the beginning of a DICOM file.

    ``complete`` tells that ``data`` is the whole file. Otherwise, None is returned while the top-level pixel data has
    not been reached, unless ``truncated``: the header is then described as far as it goes.
    """
    fp = BytesIO(data)
    pixel_data: dict[str, Any] = {}

    def stop_at_pixel_data(tag: BaseTag, vr: str | None, length: int) -> bool:
        if tag in _PIXEL_DATA_TAGS:
            pixel_data.update(tag=tag, vr=vr, length=length)
            return True
        return False

    try:
        dataset = read_partial(fp, stop_when=stop_at_pixel_data, force=True)
    except InvalidDicomError as exc:
        if not complete and not truncated:
            return None
        return _failure(f'Not a DICOM file: {exc}', file_size)
    except Exception as exc:
        # A header cut in the middle of an element: the next attempt has more of it.
        if not complete and not truncated:
            return None
        return _failure(f'The file could not be read: {exc}', file_size)
    if not pixel_data and not complete and not truncated:
        return None

    transfer_syntax = dataset.file_meta.get('TransferSyntaxUID') if dataset.file_meta else None
    reader = _Reader(data)
    meta = reader.elements(dataset.file_meta) if dataset.file_meta else []
    if transfer_syntax == DeflatedExplicitVRLittleEndian:
        reader.data = None  # pydicom read the data set from the inflated bytes: its offsets are not those of the file
    elements = reader.elements(dataset)
    if pixel_data:
        # pydicom rewinds to the start of the pixel data element when it stops.
        elements.append(_pixel_data_element(pixel_data, dataset.original_encoding[0], fp.tell() if reader.data is not None else None))
    if reader.budget < 0:
        reader.warnings.append(f'Only the first {MAX_ELEMENTS:,} elements are shown.')
    error = None
    if truncated:
        reader.warnings.append(f'Only the first {MAX_HEADER_BYTES // (1024 * 1024)} MB of the file were read: the elements after them are not shown.')
    elif reader.cut_in is not None:
        error = f'the file is truncated in the value of {reader.cut_in}'

    return {
        'fileSize': file_size,
        'transferSyntax': _transfer_syntax(transfer_syntax, dataset.original_encoding),
        'meta': meta,
        'dataset': elements,
        'warnings': reader.warnings,
        'error': error,
    }


def _failure(message: str, file_size: int | None) -> dict[str, Any]:
    return {'fileSize': file_size, 'transferSyntax': None, 'meta': [], 'dataset': [], 'warnings': [], 'error': message}


def _transfer_syntax(uid: str | None, encoding: tuple[bool | None, bool | None]) -> dict[str, Any]:
    if uid:
        uid = UID(str(uid))
        return {'uid': str(uid), 'name': uid.name if uid.name != str(uid) else None, 'guessed': False}
    # No File Meta Information: pydicom guessed the encoding from the first element.
    implicit, little_endian = encoding
    name = 'Implicit VR Little Endian' if implicit else ('Explicit VR Little Endian' if little_endian else 'Explicit VR Big Endian')
    return {'uid': None, 'name': name, 'guessed': True}


class _Reader:
    """Describes the elements of a parsed file, going back to its bytes for what pydicom does not keep."""

    def __init__(self, data: bytes | None):
        self.data = data
        self.budget = MAX_ELEMENTS
        self.warnings: list[str] = []
        # The first element whose value goes past the end of the data: pydicom reads a truncated file without a word.
        self.cut_in: BaseTag | None = None

    def elements(self, dataset: Dataset, frame: int = 0) -> list[dict[str, Any]]:
        """The elements of ``dataset`` in file order, each with its sequence items, MAX_ELEMENTS at most in all.

        pydicom parses the value of a sequence of defined length on its own: the offsets it gives within are relative
        to that value. ``frame`` is the offset in the file of the value the offsets of ``dataset`` are relative to.
        """
        # Each item has its own encoding: the items of a sequence stored as UN are implicit VR in an explicit VR file.
        implicit, little_endian = dataset.original_encoding
        described = []
        for tag in list(dataset.keys()):
            self.budget -= 1
            if self.budget < 0:
                break
            raw = dataset.get_item(tag)
            header = self._header(raw, bool(implicit), little_endian is not False, frame)
            if self.cut_in is None and header['length'] is not None and header['offset'] is not None and header['offset'] + header['length'] > len(self.data):
                self.cut_in = BaseTag(tag)
            try:
                element = dataset[tag]
            except Exception as exc:
                self.warnings.append(f'{Tag(tag)}: the value could not be decoded ({exc}).')
                described.append({**_identity(BaseTag(tag), None), **header, 'vr': header['encodedVr'] or 'UN', 'encodedVr': None, 'vm': None, **_bytes_value(raw.value)})
                continue
            # A sequence of defined length is still raw here; one of undefined length was read in place.
            defined_length_sequence = isinstance(raw, RawDataElement) and element.VR == 'SQ'
            items_frame = frame + raw.value_tell if defined_length_sequence and self.data is not None else frame
            described.append(self._element(element, header, bool(implicit), frame, items_frame))
        return described

    def _element(self, element: DataElement, header: dict[str, Any], implicit: bool, frame: int, items_frame: int) -> dict[str, Any]:
        described = {
            **_identity(element.tag, element.private_creator),
            **header,
            'vr': element.VR,
            'vrSource': 'implicit' if implicit else 'explicit',
            # A value written as UN, that pydicom decoded with the VR of the dictionary.
            'encodedVr': 'UN' if header['encodedVr'] == 'UN' and element.VR != 'UN' else None,
            'vm': element.VM,
            **_value(element),
        }
        if element.VR == 'SQ':
            described['items'] = [
                {
                    # pydicom gives the item offset in the frame of the sequence element itself.
                    'offset': frame + item.seq_item_tell if self.data is not None and hasattr(item, 'seq_item_tell') else None,
                    'undefinedLength': getattr(item, 'is_undefined_length_sequence_item', False),
                    'elements': self.elements(item, items_frame),
                }
                for item in element.value
            ]
        return described

    def _header(self, raw: RawDataElement | DataElement, implicit: bool, little_endian: bool, frame: int) -> dict[str, Any]:
        """Offset, length and encoded VR of an element, read from its header in the file.

        pydicom keeps the offset of the value only, and drops the length and VR of the elements it converts while
        reading (the File Meta Information, explicit VR sequences).
        """
        is_raw = isinstance(raw, RawDataElement)
        value_offset = raw.value_tell if is_raw else raw.file_tell
        if value_offset is not None:
            value_offset += frame
        if self.data is None or value_offset is None or value_offset < 8:
            # Deflated data set: pydicom read it from the inflated bytes, not from the file.
            length = raw.length if is_raw else None
            undefined = length == _UNDEFINED_LENGTH
            return {'offset': None, 'length': None if undefined else length, 'undefinedLength': undefined, 'encodedVr': raw.VR if is_raw else None}
        if implicit:
            start, vr, length = value_offset - 8, None, self._uint(value_offset - 4, 4, little_endian)
        else:
            vr = raw.VR if is_raw and raw.VR else None
            if vr is None:
                long_vr = self._vr(value_offset - 8)
                vr = long_vr if long_vr in _LONG_HEADER_VRS else self._vr(value_offset - 4)
            if vr in _LONG_HEADER_VRS:
                start, length = value_offset - 12, self._uint(value_offset - 4, 4, little_endian)
            else:
                start, length = value_offset - 8, self._uint(value_offset - 2, 2, little_endian)
        undefined = length == _UNDEFINED_LENGTH
        return {'offset': start, 'length': None if undefined else length, 'undefinedLength': undefined, 'encodedVr': vr}

    def _vr(self, offset: int) -> str | None:
        vr = self.data[offset : offset + 2]
        return vr.decode('ascii') if len(vr) == 2 and vr.isalpha() and vr.isupper() else None

    def _uint(self, offset: int, size: int, little_endian: bool) -> int | None:
        value = self.data[offset : offset + size]
        return int.from_bytes(value, 'little' if little_endian else 'big') if len(value) == size else None


def _pixel_data_element(pixel_data: dict[str, Any], implicit: bool | None, offset: int | None) -> dict[str, Any]:
    tag = BaseTag(pixel_data['tag'])
    undefined = pixel_data['length'] == _UNDEFINED_LENGTH
    return {
        **_identity(tag, None),
        'vr': pixel_data['vr'] or 'OW',
        'vrSource': 'implicit' if implicit else 'explicit',
        'encodedVr': None,
        'vm': 1,
        'length': None if undefined else pixel_data['length'],
        'undefinedLength': undefined,
        'offset': offset,
        'kind': 'pixel-data',
        'values': [],
        'valueCount': 0,
        'hex': None,
        'annotation': None,
        'uidNames': None,
    }


def _identity(tag: BaseTag, private_creator: str | None) -> dict[str, Any]:
    """Tag, keyword and name, from the DICOM dictionary or, for a private tag, from pydicom's private dictionary."""
    tag = BaseTag(tag)
    identity = {'tag': _format_tag(tag), 'private': tag.is_private, 'creator': private_creator, 'retired': False, 'dictVm': None}
    if tag.is_private and tag.is_private_creator:
        return {**identity, 'keyword': 'PrivateCreator', 'name': 'Private Creator'}
    if tag.is_private:
        if not private_creator:
            return {**identity, 'keyword': '[Private]', 'name': 'Private tag (no private creator found)'}
        try:
            name = private_dictionary_description(tag, private_creator)
        except KeyError:
            name = f'Private tag reserved by "{private_creator}"'
        return {**identity, 'keyword': f'[{private_creator}]', 'name': name}
    try:
        return {
            **identity,
            'keyword': keyword_for_tag(tag) or '',
            'name': dictionary_description(tag),
            'retired': dictionary_is_retired(tag),
            'dictVm': dictionary_VM(tag),
        }
    except KeyError:
        return {**identity, 'keyword': '', 'name': 'Unknown tag'}


def _value(element: DataElement) -> dict[str, Any]:
    """Kind of value, its first MAX_VALUES values as text, and a hex preview of binary ones."""
    described = {'kind': 'empty', 'values': [], 'valueCount': 0, 'hex': None, 'annotation': None, 'uidNames': None}
    vr, value = element.VR, element.value
    if vr == 'SQ':
        return {**described, 'kind': 'sequence', 'valueCount': len(value)}
    if value is None or (hasattr(value, '__len__') and len(value) == 0):
        return described
    if isinstance(value, bytes | bytearray):
        return {**described, **_bytes_value(value, as_text=vr == 'UN')}

    items = list(value) if isinstance(value, MultiValue | list | tuple) else [value]
    if vr == 'AT':
        values = [_format_tag(BaseTag(v)) for v in items[:MAX_VALUES]]
        kind = 'tags'
        annotation = (keyword_for_tag(items[0]) or None) if len(items) == 1 else None
    elif all(isinstance(v, int | float) and not isinstance(v, bool) for v in items) and vr not in ('DS', 'IS'):
        values = [_format_number(v, vr) for v in items[:MAX_VALUES]]
        kind, annotation = 'numbers', None
    else:
        values = ['' if v is None else str(v) for v in items[:MAX_VALUES]]
        kind, annotation = 'text', None

    uid_names = None
    if vr == 'UI':
        uid_names = [_uid_name(v) for v in values]
        annotation = uid_names[0] if len(values) == 1 else None
    return {**described, 'kind': kind, 'values': values, 'valueCount': len(items), 'annotation': annotation, 'uidNames': uid_names}


def _bytes_value(value: bytes | None, as_text: bool = False) -> dict[str, Any]:
    """A binary value: its hex preview, and its text when ``as_text`` and it looks like text."""
    value = bytes(value or b'')
    text = _printable_text(value) if as_text else None
    values = text.split('\\') if text is not None else []
    return {'kind': 'bytes', 'values': values, 'valueCount': len(values), 'hex': value[:HEX_PREVIEW_BYTES].hex(), 'annotation': None, 'uidNames': None}


def _uid_name(value: str) -> str | None:
    uid = UID(value)
    if uid.name == value:
        return None
    return f'{uid.name} (retired)' if uid.is_retired else uid.name


def _format_number(value: int | float, vr: str) -> str:
    if isinstance(value, int):
        return str(value)
    # Single precision floats: no noise like 0.30000001192092896.
    text = repr(float(f'{value:.7g}')) if vr in _FLOAT_VRS else repr(value)
    return text.removesuffix('.0')


def _format_tag(tag: int) -> str:
    return f'({tag >> 16:04X},{tag & 0xFFFF:04X})'


def _printable_text(value: bytes) -> str | None:
    """The bytes as text when they look like it (printable ASCII, maybe padded): typical of private elements stored as UN."""
    stripped = value.rstrip(b'\x00 ')
    if not stripped or len(value) > HEX_PREVIEW_BYTES * 16:
        return None
    if any((b < 0x20 or b > 0x7E) and b not in (0x09, 0x0A, 0x0D) for b in stripped):
        return None
    return stripped.decode('ascii')
