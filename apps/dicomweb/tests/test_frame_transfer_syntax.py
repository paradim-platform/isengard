"""Transfer syntax negotiation of WADO-RS frames (apps/dicomweb/transfer_syntax.py), and reading frames from a transcoded file."""

import io

from django.test import SimpleTestCase
from pydicom import Dataset
from pydicom.dataset import FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian

from apps.dicomweb.transfer_syntax import EXPLICIT_VR_LITTLE_ENDIAN, frame_media_type, frame_transfer_syntax, read_frames

JPEG_LOSSLESS = '1.2.840.10008.1.2.4.70'
VIEWER_ACCEPT = 'multipart/related; type=application/octet-stream; transfer-syntax=*'
PLAIN_ACCEPT = 'multipart/related; type="application/octet-stream"'


def dicom_file(rows: int, columns: int, bits: int, frames: int, pixels: bytes) -> io.BytesIO:
    """An Explicit VR Little Endian file, as Orthanc transcodes one."""
    dataset = Dataset()
    dataset.file_meta = FileMetaDataset()
    dataset.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    dataset.file_meta.MediaStorageSOPClassUID = '1.2.840.10008.5.1.4.1.1.2'
    dataset.file_meta.MediaStorageSOPInstanceUID = '1.2.3.4'
    dataset.SOPClassUID, dataset.SOPInstanceUID = '1.2.840.10008.5.1.4.1.1.2', '1.2.3.4'
    dataset.Rows, dataset.Columns, dataset.SamplesPerPixel, dataset.BitsAllocated = rows, columns, 1, bits
    dataset.NumberOfFrames = frames
    dataset.PixelData = pixels
    dataset['PixelData'].VR = 'OB' if bits == 1 else 'OW'
    buffer = io.BytesIO()
    dataset.save_as(buffer, enforce_file_format=True)
    buffer.seek(0)
    return buffer


class FrameTransferSyntaxTests(SimpleTestCase):
    def test_any_transfer_syntax_gets_the_stored_one(self):
        self.assertEqual(frame_transfer_syntax(JPEG_LOSSLESS, VIEWER_ACCEPT), (JPEG_LOSSLESS, False))

    def test_the_stored_transfer_syntax_asked_by_name_is_sent_as_is(self):
        self.assertEqual(frame_transfer_syntax(JPEG_LOSSLESS, f'multipart/related; type="image/jpeg"; transfer-syntax={JPEG_LOSSLESS}'), (JPEG_LOSSLESS, False))

    def test_no_transfer_syntax_means_explicit_vr_little_endian_so_a_compressed_frame_is_transcoded(self):
        for accept in (PLAIN_ACCEPT, f'multipart/related; type="application/octet-stream"; transfer-syntax={EXPLICIT_VR_LITTLE_ENDIAN}', '*/*', ''):
            with self.subTest(accept=accept):
                self.assertEqual(frame_transfer_syntax(JPEG_LOSSLESS, accept), (EXPLICIT_VR_LITTLE_ENDIAN, True))

    def test_another_compressed_transfer_syntax_than_the_stored_one_is_transcoded_to_explicit_vr_little_endian(self):
        self.assertEqual(frame_transfer_syntax(JPEG_LOSSLESS, 'multipart/related; type="image/jls"; transfer-syntax=1.2.840.10008.1.2.4.80'), (EXPLICIT_VR_LITTLE_ENDIAN, True))

    def test_uncompressed_little_endian_frames_are_sent_as_they_are_stored(self):
        for stored in ('1.2.840.10008.1.2', '1.2.840.10008.1.2.1', '1.2.840.10008.1.2.1.99'):
            for accept in (VIEWER_ACCEPT, PLAIN_ACCEPT):
                with self.subTest(stored=stored, accept=accept):
                    self.assertEqual(frame_transfer_syntax(stored, accept), (EXPLICIT_VR_LITTLE_ENDIAN, False))

    def test_unknown_stored_transfer_syntax_is_transcoded(self):
        self.assertEqual(frame_transfer_syntax(None, VIEWER_ACCEPT), (EXPLICIT_VR_LITTLE_ENDIAN, True))

    def test_several_media_ranges_are_read(self):
        accept = f'multipart/related; type="image/jls"; transfer-syntax=1.2.840.10008.1.2.4.80, multipart/related; type="image/jpeg"; transfer-syntax={JPEG_LOSSLESS}'

        self.assertEqual(frame_transfer_syntax(JPEG_LOSSLESS, accept), (JPEG_LOSSLESS, False))

    def test_media_types_follow_ps3_18(self):
        cases = {
            JPEG_LOSSLESS: 'image/jpeg',
            '1.2.840.10008.1.2.4.50': 'image/jpeg',
            '1.2.840.10008.1.2.4.80': 'image/jls',
            '1.2.840.10008.1.2.4.90': 'image/jp2',
            '1.2.840.10008.1.2.4.201': 'image/jphc',
            '1.2.840.10008.1.2.5': 'image/dicom-rle',
            EXPLICIT_VR_LITTLE_ENDIAN: 'application/octet-stream',
        }
        for transfer_syntax, media_type in cases.items():
            with self.subTest(transfer_syntax=transfer_syntax):
                self.assertEqual(frame_media_type(transfer_syntax), media_type)


class ReadFramesTests(SimpleTestCase):
    def test_frames_are_read_by_index(self):
        pixels = bytes(range(16))  # 2 frames of 2x2 pixels on 16 bits

        frames = read_frames(dicom_file(2, 2, 16, 2, pixels), [1, 0])

        self.assertEqual(frames, [pixels[8:], pixels[:8]])

    def test_single_bit_frames_packed_without_padding_are_read(self):
        # 3 frames of 3x1 pixels on 1 bit: 9 bits, bit 0 first. Frame 0 = 1,0,1; frame 1 = 1,1,0; frame 2 = 0,1,1.
        bits = [1, 0, 1, 1, 1, 0, 0, 1, 1]
        value = sum(bit << i for i, bit in enumerate(bits))
        pixels = value.to_bytes(2, 'little')

        frames = read_frames(dicom_file(1, 3, 1, 3, pixels), [0, 1, 2])

        self.assertEqual(frames, [bytes([0b101]), bytes([0b011]), bytes([0b110])])

    def test_out_of_range_frame_raises_index_error(self):
        with self.assertRaises(IndexError):
            read_frames(dicom_file(2, 2, 16, 2, bytes(16)), [2])
