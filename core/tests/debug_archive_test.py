"""Run with PYTHONPATH=core core/.venv/bin/python -m unittest core/tests/debug_archive_test.py."""
import base64
import io
import json
import unittest
import warnings
import wave
import zipfile
from unittest.mock import patch

from genie_core import debug_archive as codec


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        self.pcm = bytes(range(256)) * 8
        self.image = b'\xff\xd8\xff\xe0' + bytes(range(256)) + b'\xff\xd9'
        self.media = {'mime': 'image/jpeg', 'pixels': [180, 140], 'rect': [-12, 20, 90, 70],
                      'b64': base64.b64encode(self.image).decode()}
        self.log = {
            'schema': 'opengenie.debug-log', 'version': 2,
            'stats': {'first': 615.2, 'model': 'test', 'audio_lost': 0},
            'rows': [
                {'lane': 'tool', 'title': '操作前', 'media': self.media, 'at': 0,
                 'link': {'id': 'D1'}, 'ref': 'C1', 'data': {'jpeg_b64': '••••••'}},
                {'lane': 'tool', 'title': '操作后', 'at': 100, 'data': {'media': self.media}},
                {'lane': 'brain', 'title': 'AX', 'data': {'windows': [{'role': 'AXWindow'}]}},
            ],
            'audio': [{'at': 1, 'id': '../../same', 'lane': lane, 'label': '录音', 'sampleRate': rate,
                       'channels': channels, 'encoding': 'pcm_s16le', 'peaks': [0.1, 0.9],
                       'pcm': base64.b64encode(self.pcm).decode(), 'meta': {'text': '你好'}}
                      for lane, rate, channels in [('audio_mic', 16000, 1), ('audio_o5', 24000, 1),
                                                   ('audio_play', 48000, 2)]],
        }
        self.raw = codec.encode(self.log)
        self.packed = codec.pack(self.raw)

    def modified(self, change):
        with zipfile.ZipFile(io.BytesIO(self.packed)) as z:
            files = {name: z.read(name) for name in z.namelist()}
        change(files)
        out = io.BytesIO()
        with zipfile.ZipFile(out, 'w') as z:
            for name, data in files.items():
                z.writestr(name, data)
        return out.getvalue()

    def test_portable_lossless(self):
        self.assertEqual(json.loads(codec.unpack(self.packed)), self.log)
        with zipfile.ZipFile(io.BytesIO(self.packed)) as z:
            self.assertEqual(len(z.namelist()), 6)
            self.assertNotIn(self.media['b64'].encode(), z.read('manifest.json'))
            self.assertEqual(z.read('images/000000.jpg'), self.image)
            self.assertEqual(z.read('images/000001-data.jpg'), self.image)
            for i, clip in enumerate(self.log['audio']):
                with wave.open(io.BytesIO(z.read(f'audio/{i:06d}.wav'))) as wav:
                    self.assertEqual(wav.getnchannels(), clip['channels'])
                    self.assertEqual(wav.getframerate(), clip['sampleRate'])
                    self.assertEqual(wav.readframes(wav.getnframes()), self.pcm)

    def test_no_media_and_legacy(self):
        for version in (1, 2):
            log = {'schema': 'opengenie.debug-log', 'version': version, 'rows': []}
            self.assertEqual(json.loads(codec.unpack(codec.pack(codec.encode(log)))), log)

    def test_missing_and_unexpected_members(self):
        for change in (lambda files: files.pop('images/000000.jpg'), lambda files: files.pop('audio/000002.wav'),
                       lambda files: files.update({'../other': b'Stop'}), lambda files: files.pop('manifest.json')):
            with self.assertRaises(ValueError):
                codec.unpack(self.modified(change))

    def test_media_reference_rebinding(self):
        def swap(files):
            header = json.loads(files['manifest.json'])
            header['log']['rows'][0]['media']['b64']['file'] = 'images/000001-data.jpg'
            files['manifest.json'] = codec.encode(header)
        with self.assertRaises(ValueError):
            codec.unpack(self.modified(swap))

    def test_duplicate_path_and_damaged_zip(self):
        stream = io.BytesIO(self.packed)
        with warnings.catch_warnings(), zipfile.ZipFile(stream, 'a') as z:
            warnings.simplefilter('ignore', UserWarning)
            z.writestr('manifest.json', '{}')
        with self.assertRaises(ValueError):
            codec.unpack(stream.getvalue())
        with self.assertRaises(zipfile.BadZipFile):
            codec.unpack(self.packed[:100])

    def test_wav_validation(self):
        with self.assertRaises(ValueError):
            codec.unpack(self.modified(lambda f: f.update({'audio/000001.wav': b' ' * 48})))
        self.log['audio'][0]['encoding'] = 'unknown'
        with self.assertRaises(ValueError):
            codec.pack(codec.encode(self.log))

    def test_size_limits(self):
        with patch.object(codec, 'MAX_BYTES', len(self.packed) + 1):
            with self.assertRaises(ValueError):
                codec.unpack(self.packed)
        with patch.object(codec, 'MAX_IMAGE', 16):
            with self.assertRaises(ValueError):
                codec.unpack(self.packed)
            with self.assertRaises(ValueError):
                codec.pack(self.raw)

    def test_unsupported_version(self):
        self.log['version'] = 99
        with self.assertRaises(ValueError):
            codec.pack(codec.encode(self.log))
