"""The transfer syntax of the frames WADO-RS sends (PS3.18 §8.7.3.5), as Orthanc's DICOMweb plugin negotiates it.

A frame goes as Orthanc stores it when the client accepts that transfer syntax (``transfer-syntax=*``, what viewers ask, or
the stored one by name), labelled with it: ``image/jpeg; transfer-syntax=1.2.840.10008.1.2.4.70``. Otherwise, the default of
``application/octet-stream`` applies, Explicit VR Little Endian: Orthanc transcodes a compressed instance first.

Before this negotiation, compressed frames went out labelled as uncompressed ones, and viewers showed them grey.
"""

import re
import struct
from typing import BinaryIO

import pydicom

EXPLICIT_VR_LITTLE_ENDIAN = '1.2.840.10008.1.2.1'

# Stored transfer syntaxes whose frames already are Explicit VR Little Endian pixels: Implicit VR Little Endian and
# Deflated (Orthanc inflates the dataset) keep the same pixel bytes.
_LITTLE_ENDIAN_UNCOMPRESSED = {'1.2.840.10008.1.2', EXPLICIT_VR_LITTLE_ENDIAN, '1.2.840.10008.1.2.1.99'}

# PS3.18 Table 8.7.3-5: the media type of a frame in each compressed transfer syntax; application/octet-stream otherwise.
_MEDIA_TYPES = {
    **dict.fromkeys(('1.2.840.10008.1.2.4.50', '1.2.840.10008.1.2.4.51', '1.2.840.10008.1.2.4.57', '1.2.840.10008.1.2.4.70'), 'image/jpeg'),
    **dict.fromkeys(('1.2.840.10008.1.2.4.80', '1.2.840.10008.1.2.4.81'), 'image/jls'),
    **dict.fromkeys(('1.2.840.10008.1.2.4.90', '1.2.840.10008.1.2.4.91'), 'image/jp2'),
    **dict.fromkeys(('1.2.840.10008.1.2.4.92', '1.2.840.10008.1.2.4.93'), 'image/jpx'),
    **dict.fromkeys(('1.2.840.10008.1.2.4.201', '1.2.840.10008.1.2.4.202', '1.2.840.10008.1.2.4.203'), 'image/jphc'),
    '1.2.840.10008.1.2.5': 'image/dicom-rle',
}

_TRANSFER_SYNTAX_PARAMETER = re.compile(r'transfer-syntax\s*=\s*"?(\*|[0-9.]+)')


def frame_media_type(transfer_syntax: str) -> str:
    return _MEDIA_TYPES.get(transfer_syntax, 'application/octet-stream')


def frame_transfer_syntax(stored: str | None, accept: str) -> tuple[str, bool]:
    """(The transfer syntax to send the frames in, whether Orthanc must transcode the instance to it first).

    ``stored`` is the transfer syntax Orthanc holds the instance in (None when unrecorded), ``accept`` the Accept header.
    """
    if stored in _LITTLE_ENDIAN_UNCOMPRESSED:
        return EXPLICIT_VR_LITTLE_ENDIAN, False
    accepted = set(_TRANSFER_SYNTAX_PARAMETER.findall(accept))
    if stored is not None and ('*' in accepted or stored in accepted):
        return stored, False
    return EXPLICIT_VR_LITTLE_ENDIAN, True


def read_frames(dicom: BinaryIO, indices: list[int]) -> list[bytes]:
    """The frames of these 0-based ``indices``, read from an Explicit VR Little Endian file, the way Orthanc transcodes one.

    Only the frames are read, never the whole pixel data: an instance can weigh more than a gigabyte. IndexError for a
    frame the instance doesn't have.
    """
    dicom.seek(0)
    dataset = pydicom.dcmread(dicom, stop_before_pixels=True)
    # The file is left at the Pixel Data element: tag, VR, 2 reserved bytes, then its 4-byte length (PS3.5 §7.1.2).
    _, _, _, length = struct.unpack('<HH2s2xI', dicom.read(12))
    start = dicom.tell()

    frame_bits = dataset.Rows * dataset.Columns * int(dataset.get('SamplesPerPixel', 1)) * dataset.BitsAllocated
    count = int(dataset.get('NumberOfFrames') or 1)
    frames = []
    for index in indices:
        if not 0 <= index < count or (index + 1) * frame_bits > length * 8:
            raise IndexError(f'Frame {index + 1} out of range: the instance has {count}')
        first_bit = index * frame_bits
        dicom.seek(start + first_bit // 8)
        if frame_bits % 8 == 0:
            frames.append(dicom.read(frame_bits // 8))
        else:
            # BitsAllocated 1: the frames are packed without padding, bit 0 first (PS3.5 §8.1.1).
            shift = first_bit % 8
            value = int.from_bytes(dicom.read((shift + frame_bits + 7) // 8), 'little') >> shift
            frames.append((value & ((1 << frame_bits) - 1)).to_bytes((frame_bits + 7) // 8, 'little'))
    return frames
