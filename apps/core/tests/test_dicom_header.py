"""The header of an instance, read for the tags explorer (apps.core.services.dicom_header).

The files are written with pydicom; Orthanc is replaced by a stream of chunks of them.
"""

import io
from unittest.mock import AsyncMock, patch

from django.test import SimpleTestCase
from pydicom.dataelem import DataElement
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.filewriter import dcmwrite
from pydicom.sequence import Sequence
from pydicom.uid import CTImageStorage, ExplicitVRLittleEndian, ImplicitVRLittleEndian

from apps.core.services import dicom_header
from apps.core.services.dicom_header import parse_header, read_instance_header

OPEN_INSTANCE_FILE = 'apps.core.services.orthanc.open_instance_file'
PIXEL_DATA = b'\x01\x02' * 50_000


def _dicom_bytes(transfer_syntax=ExplicitVRLittleEndian, pixel_data: bytes | None = PIXEL_DATA, **elements) -> bytes:
    ds = Dataset()
    ds.SOPClassUID = CTImageStorage
    ds.SOPInstanceUID = '1.2.3.4.5'
    ds.PatientName = 'Doe^John'
    ds.Modality = 'CT'
    ds.ImageType = ['ORIGINAL', 'PRIMARY', 'AXIAL']
    ds.Rows = 512
    ds.PixelSpacing = [0.5, 0.5]
    referenced = Dataset()
    referenced.ReferencedSOPClassUID = CTImageStorage
    referenced.ReferencedSOPInstanceUID = '1.2.3.4.6'
    ds.ReferencedImageSequence = Sequence([referenced, Dataset()])
    block = ds.private_block(0x0009, 'GEMS_IDEN_01', create=True)
    block.add_new(0x01, 'LO', 'GE_GENESIS_FF')
    for keyword, value in elements.items():
        if isinstance(value, DataElement):
            ds.add(value)
        else:
            setattr(ds, keyword, value)
    if pixel_data is not None:
        ds.PixelData = pixel_data
        ds['PixelData'].VR = 'OW'
    ds.file_meta = FileMetaDataset()
    ds.file_meta.MediaStorageSOPClassUID = ds.SOPClassUID
    ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
    ds.file_meta.TransferSyntaxUID = transfer_syntax
    buffer = io.BytesIO()
    dcmwrite(buffer, ds, enforce_file_format=True)
    return buffer.getvalue()


def _element(header: dict, tag: str, section: str = 'dataset') -> dict:
    return next(element for element in header[section] if element['tag'] == tag)


class TestParseHeader(SimpleTestCase):
    def test_describes_every_element_with_its_encoding(self):
        data = _dicom_bytes()

        header = parse_header(data, len(data))

        self.assertIsNone(header['error'])
        self.assertEqual(header['transferSyntax'], {'uid': ExplicitVRLittleEndian, 'name': 'Explicit VR Little Endian', 'guessed': False})
        self.assertEqual(_element(header, '(0002,0010)', 'meta')['values'], [ExplicitVRLittleEndian])
        patient_name = _element(header, '(0010,0010)')
        self.assertEqual(
            {key: patient_name[key] for key in ('keyword', 'name', 'vr', 'vrSource', 'vm', 'length', 'kind', 'values')},
            {
                'keyword': 'PatientName',
                'name': "Patient's Name",
                'vr': 'PN',
                'vrSource': 'explicit',
                'vm': 1,
                'length': 8,
                'kind': 'text',
                'values': ['Doe^John'],
            },
        )
        self.assertEqual(_element(header, '(0008,0008)')['values'], ['ORIGINAL', 'PRIMARY', 'AXIAL'])
        self.assertEqual(_element(header, '(0028,0010)')['kind'], 'numbers')
        self.assertEqual(_element(header, '(0008,0016)')['annotation'], 'CT Image Storage')

    def test_offsets_point_at_the_elements_and_items_in_the_file(self):
        data = _dicom_bytes()

        header = parse_header(data, len(data))

        sequence = _element(header, '(0008,1140)')
        nested = sequence['items'][0]['elements'][1]
        self.assertEqual(nested['keyword'], 'ReferencedSOPInstanceUID')
        self.assertEqual(data[nested['offset'] : nested['offset'] + 4], b'\x08\x00\x55\x11')
        item_offset = sequence['items'][0]['offset']
        self.assertEqual(data[item_offset : item_offset + 4], b'\xfe\xff\x00\xe0')
        self.assertEqual(len(sequence['items']), 2)
        self.assertEqual(sequence['items'][1]['elements'], [])

    def test_private_tags_are_named_after_their_creator(self):
        data = _dicom_bytes()

        header = parse_header(data, len(data))

        self.assertEqual(_element(header, '(0009,0010)')['keyword'], 'PrivateCreator')
        private = _element(header, '(0009,1001)')
        self.assertEqual((private['keyword'], private['creator'], private['private']), ('[GEMS_IDEN_01]', 'GEMS_IDEN_01', True))
        self.assertEqual(private['name'], 'Full fidelity')  # pydicom's private dictionary

    def test_pixel_data_is_described_but_not_read(self):
        data = _dicom_bytes()

        header = parse_header(data, len(data))

        pixel_data = header['dataset'][-1]
        self.assertEqual((pixel_data['tag'], pixel_data['kind'], pixel_data['vr'], pixel_data['length']), ('(7FE0,0010)', 'pixel-data', 'OW', len(PIXEL_DATA)))
        self.assertEqual(data[pixel_data['offset'] : pixel_data['offset'] + 4], b'\xe0\x7f\x10\x00')

    def test_waits_for_the_pixel_data_before_describing_a_partial_file(self):
        data = _dicom_bytes()
        pixel_offset = parse_header(data)['dataset'][-1]['offset']

        self.assertIsNone(parse_header(data[: pixel_offset - 10], complete=False))
        header = parse_header(data[: pixel_offset + 12], complete=False)

        self.assertEqual(header['dataset'][-1]['kind'], 'pixel-data')

    def test_a_file_without_pixel_data_is_read_to_its_end(self):
        data = _dicom_bytes(pixel_data=None)

        self.assertIsNone(parse_header(data, complete=False))
        header = parse_header(data, complete=True)

        self.assertEqual(header['dataset'][-1]['tag'], '(0028,0030)')

    def test_implicit_vr_comes_from_the_dictionary(self):
        data = _dicom_bytes(transfer_syntax=ImplicitVRLittleEndian)

        header = parse_header(data, len(data))

        patient_name = _element(header, '(0010,0010)')
        self.assertEqual((patient_name['vr'], patient_name['vrSource']), ('PN', 'implicit'))
        self.assertEqual(_element(header, '(0002,0010)', 'meta')['vrSource'], 'explicit')
        nested = _element(header, '(0008,1140)')['items'][0]['elements'][1]
        self.assertEqual(data[nested['offset'] : nested['offset'] + 4], b'\x08\x00\x55\x11')

    def test_a_value_stored_as_un_is_decoded_with_the_dictionary_vr(self):
        # pydicom would write the dictionary VR: the element is written as OB, whose header is that of UN, then renamed.
        data = _dicom_bytes(StudyDescription=DataElement(0x00081030, 'OB', b'Brain MRI '))
        data = data.replace(b'\x08\x00\x30\x10OB', b'\x08\x00\x30\x10UN')

        header = parse_header(data, len(data))

        description = _element(header, '(0008,1030)')
        self.assertEqual((description['vr'], description['encodedVr'], description['values']), ('LO', 'UN', ['Brain MRI']))

    def test_long_values_are_cut(self):
        lut = list(range(5000))
        data = _dicom_bytes(RedPaletteColorLookupTableData=DataElement(0x00281201, 'OW', b'\xab' * 4096), LUTData=DataElement(0x00283006, 'US', lut))

        header = parse_header(data, len(data))

        binary = _element(header, '(0028,1201)')
        self.assertEqual((binary['kind'], binary['length'], len(binary['hex'])), ('bytes', 4096, 2 * dicom_header.HEX_PREVIEW_BYTES))
        numbers = _element(header, '(0028,3006)')
        self.assertEqual((numbers['valueCount'], len(numbers['values'])), (5000, dicom_header.MAX_VALUES))

    def test_a_truncated_file_is_reported(self):
        data = _dicom_bytes()
        sequence = _element(parse_header(data), '(0008,1140)')

        header = parse_header(data[: sequence['offset'] + 40], complete=True)

        self.assertEqual(header['error'], 'the file is truncated in the value of (0008,1140)')
        self.assertEqual(header['dataset'][-1]['tag'], '(0008,1140)')


class _FakeFileStream:
    """What orthanc.open_instance_file returns: the file, chunk by chunk, counting the chunks read."""

    def __init__(self, data: bytes, chunk_size: int):
        self.size = len(data)
        self._chunks = [data[i : i + chunk_size] for i in range(0, len(data), chunk_size)]
        self.read = 0
        self.closed = False

    async def chunks(self):
        for chunk in self._chunks:
            self.read += 1
            yield chunk

    async def aclose(self):
        self.closed = True


class TestReadInstanceHeader(SimpleTestCase):
    async def test_stops_downloading_at_the_pixel_data(self):
        data = _dicom_bytes(pixel_data=b'\x00' * 2_000_000)
        stream = _FakeFileStream(data, 64 * 1024)

        with patch(OPEN_INSTANCE_FILE, new=AsyncMock(return_value=stream)) as open_file:
            header = await read_instance_header('instance-1')

        open_file.assert_awaited_once_with('instance-1')
        self.assertEqual(header['dataset'][-1]['kind'], 'pixel-data')
        self.assertEqual(header['fileSize'], len(data))
        self.assertEqual(stream.read, 1)
        self.assertTrue(stream.closed)

    async def test_reads_a_file_without_pixel_data_to_its_end(self):
        data = _dicom_bytes(pixel_data=None, EncapsulatedDocument=b'%PDF' * 75_000)
        stream = _FakeFileStream(data, 64 * 1024)

        with patch(OPEN_INSTANCE_FILE, new=AsyncMock(return_value=stream)):
            header = await read_instance_header('instance-1')

        self.assertEqual(stream.read, len(stream._chunks))
        self.assertEqual(_element(header, '(0042,0011)')['length'], 300_000)
        self.assertEqual((header['warnings'], header['error']), ([], None))

    async def test_a_huge_header_is_shown_as_far_as_it_was_read(self):
        data = _dicom_bytes(pixel_data=None, EncapsulatedDocument=b'%PDF' * 75_000)
        stream = _FakeFileStream(data, 64 * 1024)

        with patch(OPEN_INSTANCE_FILE, new=AsyncMock(return_value=stream)), patch.object(dicom_header, 'MAX_HEADER_BYTES', 128 * 1024):
            header = await read_instance_header('instance-1')

        self.assertEqual(stream.read, 2)
        self.assertEqual(_element(header, '(0010,0010)')['values'], ['Doe^John'])
        self.assertEqual(len(header['warnings']), 1)
