"""Mac download and Practice share only exact, verified source audio."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from music_studio import discovery as d
from music_studio.downloads import Downloads
from music_studio.practice_audio import PracticeAudio
from music_studio.server import Studio


VIDEO = 'abcdefghijk'


class YouTubeWavTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        tools = self.root / 'bin'
        tools.mkdir()
        (tools / 'yt-dlp').touch()
        self.decoder = shutil.which('ffmpeg')
        self.studio = Studio(self.root, self.decoder or 'ffmpeg')
        self.studio.presentation = 'mac'
        self.discovery = self.studio.discovery = d.Discovery(self.root, tools, self.studio.ffmpeg, verify_playback=True,
                                                             download_directory=self.root / 'downloads')
        self.downloads = self.studio.downloader = Downloads(self.root, tools, self.root / 'downloads')
        self.addCleanup(self.studio.close)
        self.item = self.discovery._public(d.normalize({'id': VIDEO, 'title': 'Origin'}, strict_identity=True))
        self.body = dict(urls=['https://youtu.be/' + VIDEO + '?t=3'], mode='audio', format='wav', resolution='any')

    def download(self):
        self.downloads.start(self.body, discovery=self.discovery)
        self.downloads.worker.join(12)
        state = self.downloads.state()
        self.assertFalse(state['busy'], state)
        return state['jobs'][-1]

    def prepare(self):
        response = self.discovery.prepare({'item': self.item, 'mode': 'audio'})
        identity = response['requestId']
        self.assertTrue(self.discovery.jobs[identity]['done'].wait(5))
        self.assertEqual(self.discovery.status(identity)['status'], 'ready')
        return self.discovery.select(identity)[0]

    @staticmethod
    def fixture(job, args, **kwargs):
        with wave.open(str(kwargs['workspace'] / 'selected.wav'), 'wb') as audio:
            audio.setparams((1, 2, 48000, 0, 'NONE', ''))
            audio.writeframes(bytes(96000))
        return (VIDEO + '\n' + json.dumps('Test / recording') + '\n').encode()

    def test_wav_download_can_be_practised_without_a_second_request(self):
        with patch.object(self.discovery, '_command', side_effect=self.fixture) as command:
            first = self.download()
            self.assertEqual(first['status'], 'done', first)
            self.assertEqual(command.call_args.args[1][-1], 'https://www.youtube.com/watch?v=' + VIDEO)
            target = self.downloads.select(first['savedFile'])
            self.assertEqual(target.parent, self.downloads.output)
            original = target.read_bytes()
            self.assertEqual(self.prepare().read_bytes(), original)
            self.assertNotEqual(self.prepare(), target)
            target.write_bytes(b'user modification')
            second = self.download()
            self.assertNotEqual(first['savedFile'], second['savedFile'])
            self.assertEqual(self.downloads.select(second['savedFile']).read_bytes(), original)
            self.assertEqual(target.read_bytes(), b'user modification')
            command.assert_called_once()

    def test_paste_practice_and_download_after_cache_eviction_and_restart(self):
        with patch.object(self.discovery, '_command', side_effect=self.fixture):
            first = self.download()
        original = self.downloads.select(first['savedFile'])
        self.discovery._playback_path(VIDEO, 'wav').unlink()
        self.discovery.close()
        self.discovery = self.studio.discovery = d.Discovery(
            self.root, self.root / 'bin', self.studio.ffmpeg, verify_playback=True,
            download_directory=self.downloads.output)
        with patch.object(d, 'build_opener', side_effect=AssertionError('Unnecessary network lookup')), \
                patch.object(self.discovery, '_command', side_effect=AssertionError('Unnecessary download')):
            request = self.discovery.request({'action': 'search', 'query': self.body['urls'][0]})
            identity = request['requestId']
            self.assertTrue(self.discovery.jobs[identity]['done'].wait(3))
            self.item = self.discovery.status(identity)['items'][0]
            self.assertEqual(self.item['kind'], 'song')
            self.assertEqual(self.item['id'], VIDEO)
            self.assertEqual(self.download()['savedFile'], first['savedFile'])
            self.assertEqual(len(self.downloads.files()), 1)
            restored = self.prepare()
            self.assertNotEqual(restored, original)
            self.assertEqual(restored.read_bytes(), original.read_bytes())

    def test_replaced_wav_and_untrusted_receipt_are_not_opened(self):
        from music_studio.mac_youtube_wav import saved_wav
        with patch.object(self.discovery, '_command', side_effect=self.fixture):
            first = self.download()
        original = self.downloads.select(first['savedFile'])
        self.assertTrue(saved_wav(self.discovery, VIDEO))
        original.write_bytes(b'changed')
        self.assertIsNone(saved_wav(self.discovery, VIDEO))
        original.unlink()
        original.symlink_to(self.discovery._playback_path(VIDEO, 'wav'))
        self.assertIsNone(saved_wav(self.discovery, VIDEO))
        receipt = self.discovery.directory / 'saved-wavs' / VIDEO
        for invalid in ('bad json', '[]', '[null, null]', '["../private.wav", null]'):
            receipt.write_text(invalid)
            self.assertIsNone(saved_wav(self.discovery, VIDEO))

    def test_verified_practice_media_can_be_saved_offline(self):
        if not self.decoder:
            self.skipTest('Requires FFmpeg')
        path = self.discovery._playback_path(VIDEO, 'video')
        subprocess.run([self.decoder, '-v', 'error', '-f', 'lavfi', '-i', 'color=size=96x96:duration=1',
                        '-f', 'lavfi', '-i', 'sine=duration=1:sample_rate=48000', '-c:v', 'mjpeg',
                        '-c:a', 'aac', str(path)], check=True)
        with patch.object(self.discovery, '_command', side_effect=AssertionError('Unexpected remote request')):
            self.studio.select_source(self.prepare(), 'Origin')
            selected = self.discovery.latest_prepare
            result = self.download()
            self.assertEqual(result['status'], 'done', result)
            self.assertEqual(self.discovery.latest_prepare, selected)
            with wave.open(str(self.downloads.select(result['savedFile'])), 'rb') as audio:
                self.assertEqual(audio.getframerate(), 48000)
                self.assertGreaterEqual(audio.getnframes(), 48000)
            audio = self.studio.practice_audio = PracticeAudio(self.studio)
            request = audio.request({'kind': 'source', 'sourceRevision': self.studio.source_revision})
            audio.worker.join(10)
            rendered = audio.file(request['requestId'])[0]
            decoded = subprocess.check_output([self.decoder, '-v', 'error', '-i', str(rendered), '-f', 's16le', '-'])
            self.assertGreaterEqual(len(decoded), 96000)

    def test_wrong_identity_invalid_audio_and_verification_do_not_publish_a_file(self):
        def wrong(*args, **kw):
            return self.fixture(*args, **kw).replace(VIDEO.encode(), b'otherABC123')

        def truncated(*args, **kw):
            reply = self.fixture(*args, **kw)
            path = kw['workspace'] / 'selected.wav'
            path.write_bytes(path.read_bytes()[:100])
            return reply

        for outcome in (wrong, truncated, d._provider_error(b"Sign in to confirm you're not a bot ?secret")):
            with patch.object(self.discovery, '_command', side_effect=outcome) as provider:
                result = self.download()
                self.assertEqual(result['status'], 'failed')
                self.assertNotIn('secret', result['error'])
                provider.assert_called_once()
                self.assertEqual(self.downloads.files(), [])
                self.assertFalse(self.discovery._cached(VIDEO, 'wav'))
        self.assertIn('verification', result['error'])


if __name__ == '__main__':
    unittest.main()
