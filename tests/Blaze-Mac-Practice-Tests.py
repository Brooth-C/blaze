"""Practice sessions survive restart and stay bound to their original recording."""
import hashlib
import http.client
import io
import json
from pathlib import Path
import runpy
import struct
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from music_studio.practice_sessions import PracticeSessions
from music_studio.server import Studio, create_server
from music_studio.stem_jobs import StemJobs


def recording():
    output = io.BytesIO()
    with wave.open(output, 'wb') as audio:
        audio.setparams((2, 2, 44100, 0, 'NONE', 'not compressed'))
        audio.writeframes(struct.pack('<hh', 1000, -1000) * (44100 * 2))
    return output.getvalue()


def analysis_for(source):
    return {'schema_version': 1, 'duration': 2, 'analysis_seconds': 1,
            'source_sha256': hashlib.sha256(Path(source).read_bytes()).hexdigest(),
            'engine_version': 'overlap1', 'key': 'C major', 'tempo_bpm': 120,
            'model': {'name': 'Controlled recognition', 'sha256': 'practice-model',
                      'frontend_sha256': 'practice-frontend'},
            'beats': [0, .5, 1, 1.5], 'chords': [{'start': 0, 'end': 2, 'chord': 'C:maj'}]}


class PianoSeparator:
    def __call__(self, *_):
        return self

    def separate(self, source, folder, progress, cancel_event):
        rows = {}
        for stem in ('piano', 'accompaniment'):
            target = folder / (stem + '.wav')
            target.write_bytes(recording())
            rows[stem] = target
        return rows


class PackagedPianoTests(unittest.TestCase):
    def test_metal_receipt_requires_completed_non_silent_inference(self):
        package_test = Path(__file__).with_name('Blaze-Mac-Package-Tests.py')
        check = runpy.run_path(str(package_test))['packaged_metal_timing']
        timing = {'backend': 'mlx-metal', 'completed': True, 'completed_chunks': 2,
                  'silent_chunks': 0, 'inference_seconds': 1.25, 'metal_mask': True,
                  'band_groups': 10, 'fused_residual_norm': True,
                  'process_lifetime_peak_allocated_bytes': 1000000, 'fused_rotation': False}
        prefix = 'BLAZE_SEPARATION_TIMING '
        line = prefix + json.dumps(timing)
        self.assertEqual(check('BLAZE_CHORD_DECODER rust\n' + line + '\n'), timing)
        fallback = {**timing, 'fused_residual_norm': False, 'residual_norm_fallback': 'mismatch'}
        self.assertEqual(check(prefix + json.dumps(fallback)), fallback)
        for invalid in ('', line + '\n' + line, prefix + '{}'):
            with self.assertRaises(AssertionError):
                check(invalid)
        for change in ({'backend': 'onnx'}, {'metal_mask': False}, {'completed': False}, {'silent_chunks': 2},
                       {'band_groups': 62}, {'fused_residual_norm': False},
                       {'completed_chunks': 0}, {'inference_seconds': 0}, {'inference_seconds': float('nan')},
                       {'process_lifetime_peak_allocated_bytes': 0}):
            with self.subTest(change=change), self.assertRaises(AssertionError):
                check(prefix + json.dumps({**timing, **change}))


class PracticeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.source = self.root / 'Original song.wav'
        self.source.write_bytes(recording())
        self.other = self.root / 'Another song.wav'
        self.other.write_bytes(recording() + b'other')
        self.data = self.root / 'state'
        self.studios = []
        self.studio, self.practice = self.make_studio(self.source)

    def tearDown(self):
        for studio in self.studios:
            studio.close()

    def make_studio(self, source=None):
        studio = Studio(self.data, 'ffmpeg', source)
        studio.presentation = 'mac'
        studio.stems = StemJobs(studio, separator_factory=PianoSeparator())
        practice = PracticeSessions(studio)
        studio.practice_sessions = practice
        self.studios.append(studio)
        return studio, practice

    def save(self, **changes):
        body = {'sourceRevision': self.studio.source_revision, 'position': .5, 'rate': .75,
                'loopStart': .2, 'loopEnd': 1.2, 'loopEnabled': True, 'mode': 'original'}
        body.update(changes)
        return self.practice.save(body)

    def prepare_piano(self):
        self.studio.stems.start('piano')
        self.studio.stems.worker.join(timeout=5)
        self.assertEqual(self.studio.stems.snapshot()['status'], 'done')
        return self.studio.stems.snapshot()['jobId']

    def test_original_settings_round_trip_after_process_restart(self):
        answer = self.save()
        saved = answer['saved']
        self.assertEqual(answer['current']['id'], saved['id'])
        self.studio.close()
        next_studio, next_practice = self.make_studio()
        opened = next_practice.open({'id': saved['id']})
        self.assertEqual(next_studio.source, self.source)
        self.assertEqual(opened['settings'], saved['settings'])
        self.assertEqual(opened['current']['recordingId'], answer['recordingId'])
        self.assertIsNone(opened['notice'])

    def test_autosave_reuses_session_and_keeps_paths_private(self):
        first = self.save()
        second = self.save(sessionId=first['saved']['id'], position=.9, rate=1.25)
        third = self.save(position=.7)
        self.assertEqual(first['saved']['id'], second['saved']['id'])
        self.assertEqual(first['saved']['id'], third['saved']['id'])
        self.assertEqual(len(self.practice.snapshot()['sessions']), 1)
        self.assertNotIn(str(self.root), json.dumps(second))
        self.assertEqual(len(second['recordingId']), 64)

    def test_chord_transpose_and_audio_pitch_are_independent_saved_settings(self):
        saved = self.save(transpose=5, audioPitch=-2)['saved']
        self.studio.close()
        _, practice = self.make_studio()
        opened = practice.open({'id': saved['id']})
        self.assertEqual(opened['settings']['transpose'], 5)
        self.assertEqual(opened['settings']['audioPitch'], -2)

    def test_older_saved_practice_defaults_optional_audio_to_original_pitch(self):
        saved = self.save(transpose=3)['saved']
        path = self.practice.records_root / (saved['id'] + '.json')
        row = json.loads(path.read_text())
        row['settings'].pop('audioPitch')
        path.write_text(json.dumps(row))
        self.studio.close()
        _, practice = self.make_studio()
        opened = practice.open({'id': saved['id']})
        self.assertEqual(opened['settings']['transpose'], 3)
        self.assertEqual(opened['settings']['audioPitch'], 0)

    def test_settings_are_validated_before_saving(self):
        for changes in ({'rate': float('nan')}, {'rate': True}, {'rate': 2},
                        {'position': float('inf')}, {'position': -1},
                        {'loopStart': 2, 'loopEnd': 1}, {'loopEnd': None},
                        {'loopEnabled': 'true'}, {'mode': 'voice'}, {'sourceRevision': True},
                        {'audioPitch': True}, {'audioPitch': 13}, {'audioPitch': -13}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.save(**changes)
        self.assertEqual(self.practice.snapshot()['sessions'], [])

    def test_stale_save_open_and_foreign_session_are_rejected(self):
        first = self.save()['saved']
        old_revision = self.studio.source_revision
        self.studio.open_local_file(self.other)
        for action in (lambda: self.save(sourceRevision=old_revision),
                       lambda: self.save(sessionId=first['id']),
                       lambda: self.practice.open({'id': first['id'], 'sourceRevision': old_revision}),
                       lambda: self.practice.open({'id': '../../private'})):
            with self.assertRaises(ValueError):
                action()
        self.assertEqual(self.studio.source, self.other)

    def test_track_switch_cannot_relabel_old_practice_metadata(self):
        job = self.prepare_piano()
        before = self.practice.snapshot()
        origin = self.practice._origin

        def switch_after_reading_origin():
            value = origin()
            self.studio.open_local_file(self.other)
            return value

        with patch.object(self.practice, '_origin', side_effect=switch_after_reading_origin):
            answer = self.practice.snapshot()
        self.assertEqual(answer['recordingId'], before['recordingId'])
        self.assertEqual(answer['pianoJobId'], job)
        self.assertEqual(answer['sourceRevision'], before['sourceRevision'])
        self.assertNotEqual(answer['sourceRevision'], self.studio.source_revision)

    def test_import_cannot_relabel_empty_practice_metadata(self):
        studio, practice = self.make_studio()
        revision = studio.source_revision
        origin = practice._origin

        def import_after_reading_origin():
            value = origin()
            studio.open_local_file(self.other)
            return value

        with patch.object(practice, '_origin', side_effect=import_after_reading_origin):
            answer = practice.snapshot()
        self.assertIsNone(answer['recordingId'])
        self.assertEqual(answer['sourceRevision'], revision)
        self.assertNotEqual(answer['sourceRevision'], studio.source_revision)

    def test_imported_audio_is_retained_when_switching_during_save(self):
        imported = self.studio.incoming / 'upload.wav'
        data = recording()
        imported.write_bytes(data)
        self.studio.select_source(imported, 'My recording.wav', imported=True)
        actual_open = Path.open
        switched = False
        studio = self.studio
        other = self.other

        class PinnedReader:
            def __init__(self, wrapped):
                self.wrapped = wrapped

            def __enter__(self):
                return self

            def __exit__(self, *_):
                self.close()

            def close(self):
                self.wrapped.close()

            def fileno(self):
                return self.wrapped.fileno()

            def read(self, amount):
                nonlocal switched
                if not switched:
                    switched = True
                    studio.open_local_file(other)
                return self.wrapped.read(amount)

        def open_file(path, mode='r', *args, **kwargs):
            result = actual_open(path, mode, *args, **kwargs)
            return PinnedReader(result) if path == imported and mode == 'rb' else result

        with patch.object(Path, 'open', open_file):
            saved = self.save()
        self.assertFalse(imported.exists())
        self.assertIsNone(saved['current'], 'A late save changed the active recording')
        identity = saved['saved']['id']
        self.studio.close()
        next_studio, next_practice = self.make_studio()
        next_practice.open({'id': identity})
        self.assertEqual(next_studio.source.read_bytes(), data)
        self.assertEqual(next_studio.imported, False)

    def test_native_original_changed_or_missing_does_not_restore_old_practice(self):
        saved = self.save()['saved']
        self.source.write_bytes(b'a revised mix')
        self.assertFalse(self.practice.snapshot()['sessions'][0]['available'])
        with self.assertRaisesRegex(ValueError, 'missing or has changed'):
            self.practice.open({'id': saved['id']})
        self.source.unlink()
        self.assertFalse(self.practice.snapshot()['sessions'][0]['available'])

    def test_original_piano_backing_share_identity_and_restore_saved_mode(self):
        before = self.practice.snapshot()['recordingId']
        job = self.prepare_piano()
        for stem in ('source', 'piano', 'accompaniment'):
            self.studio.stems.select(job, stem)
            self.assertEqual(self.practice.snapshot()['recordingId'], before)
            self.assertEqual(self.practice.snapshot()['pianoJobId'], job)
        saved = self.save(mode='backing')['saved']
        self.studio.close()
        next_studio, next_practice = self.make_studio()
        opened = next_practice.open({'id': saved['id']})
        self.assertEqual(opened['settings']['mode'], 'backing')
        self.assertEqual(next_studio.stems.selected_stem(), 'accompaniment')
        self.assertEqual(opened['recordingId'], before)

    def test_piano_preference_defaults_safely_and_failed_save_preserves_other_settings(self):
        path = self.studio.appearance_path
        for settings in ({'appearance': 'light'}, {'appearance': 'light', 'pianoSpeed': []}):
            with self.subTest(settings=settings):
                path.write_text(json.dumps(settings))
                studio, _ = self.make_studio()
                self.assertEqual(studio.state_snapshot()['pianoSpeed'], 'quality')
                self.assertEqual(studio.appearance, 'light')
                with patch.object(Path, 'replace', side_effect=OSError('disk full')), self.assertRaises(OSError):
                    studio.set_piano_speed('fast')
                self.assertEqual(studio.state_snapshot()['pianoSpeed'], 'quality')
                self.assertEqual(json.loads(path.read_text()), settings)
                self.assertFalse(path.with_suffix('.tmp').exists())

    def test_fast_pair_survives_restart_and_remains_available_until_quality_upgrade(self):
        self.studio.set_piano_speed('fast')
        self.studio.set_rhythm_backend('coreml')
        self.studio.set_appearance('dark')
        fast = self.prepare_piano()
        saved = self.save(mode='piano')['saved']
        self.studio.close()
        self.studio, self.practice = self.make_studio()
        self.assertEqual(self.studio.state_snapshot()['pianoSpeed'], 'fast')
        reopened = self.practice.open({'id': saved['id']})
        self.assertEqual(reopened['pianoJobId'], fast)
        self.assertFalse(reopened['pianoNeedsUpgrade'])
        self.assertEqual(self.studio.stems.selected_stem(), 'piano')

        self.studio.set_piano_speed('quality')
        state = self.practice.snapshot()
        self.assertTrue(state['pianoNeedsUpgrade'])
        self.assertFalse(state['pianoCanUpgrade'])
        self.assertEqual(state['pianoJobId'], fast)
        self.assertIsNone(self.studio.stems.worker)
        for stem in ('piano', 'accompaniment'):
            self.assertTrue(self.studio.stems.file(fast, stem).is_file())
        self.studio.stems.select(fast, 'source')
        self.assertTrue(self.practice.snapshot()['pianoCanUpgrade'])
        quality = self.prepare_piano()
        self.assertNotEqual(quality, fast)
        for speed in ('quality', 'fast'):
            self.studio.set_piano_speed(speed)
            state = self.practice.snapshot()
            self.assertFalse(state['pianoNeedsUpgrade'])
            self.assertEqual(state['pianoJobId'], quality)
            self.assertEqual(state['current']['pianoJobId'], quality)
            self.assertEqual(state['recordingId'], reopened['recordingId'])

    def test_missing_piano_outputs_fall_back_to_known_original(self):
        job = self.prepare_piano()
        saved = self.save(mode='piano')['saved']
        self.studio.stems.file(job, 'piano').unlink()
        opened = self.practice.open({'id': saved['id']})
        self.assertEqual(opened['settings']['mode'], 'original')
        self.assertIn('original', opened['notice'])
        self.assertEqual(self.studio.source.read_bytes(), self.source.read_bytes())

    def test_library_validates_only_matching_pairs_once_and_rechecks_on_refresh(self):
        first = self.prepare_piano()
        first_id = self.save(mode='piano')['saved']['id']
        newer = self.prepare_piano()
        self.studio.select_source(self.other, self.other.name)
        second = self.prepare_piano()
        second_id = self.save(mode='piano')['saved']['id']
        jobs = self.studio.stems
        with patch.object(jobs, 'file', wraps=jobs.file) as lookup:
            state = self.practice.snapshot()
        pairs = {item['id']: item['pianoJobId'] for item in state['sessions']}
        self.assertEqual(pairs, {first_id: newer, second_id: second})
        self.assertEqual(state['current']['pianoJobId'], second)
        for stem in ('piano', 'accompaniment'):
            self.assertCountEqual([call.args[0] for call in lookup.call_args_list if call.args[1] == stem],
                                  [newer, second])
        jobs.file(newer, 'piano').unlink()
        jobs.file(second, 'accompaniment').unlink()
        state = self.practice.snapshot()
        pairs = {item['id']: item['pianoJobId'] for item in state['sessions']}
        self.assertEqual(pairs, {first_id: first, second_id: None})
        self.assertIsNone(state['pianoJobId'])
        self.assertTrue(state['current']['available'])

    def test_completed_analysis_is_saved_and_restored_without_running_models(self):
        saved = self.save()['saved']
        bundle = SimpleNamespace(structured=False, metadata={'sha256': 'practice-model'},
                                 manifest={'frontend': {'sha256': 'practice-frontend'}})

        class Recognition:
            def __init__(self, *_):
                pass

            def check(self):
                pass

            def cancel(self):
                pass

            def analyze(self, source, progress):
                return analysis_for(source)

        with patch('music_studio.server.ModelBundle', return_value=bundle), \
                patch('music_studio.server.Analyzer', Recognition):
            self.studio.analyze('powerful')
            self.studio.worker.join(timeout=5)
        self.assertEqual(self.studio.state['analysisTask']['status'], 'done')
        analysis = self.studio.state['result']['analysis_id']
        self.assertEqual(self.practice.snapshot()['guide']['analysisId'], analysis)
        self.studio.close()
        _, next_practice = self.make_studio()
        with patch('music_studio.server.ModelBundle', side_effect=AssertionError('No model rerun')):
            restored = next_practice.open({'id': saved['id']})
        self.assertEqual(restored['guide']['analysisId'], analysis)
        self.assertEqual(restored['guide']['chords'][0]['chord'], 'C:maj')
        self.assertNotIn('waveform', restored['guide'])

    def test_selected_stem_analysis_does_not_replace_original_guide(self):
        job = self.prepare_piano()
        original = self.studio.store.save(analysis_for(self.source))
        key = self.studio.stems.recording_identity(job)
        self.studio.remember_analysis(key, original)
        self.save()
        self.studio.stems.select(job, 'piano')
        different = dict(original, key='F major', chords=[{'start': 0, 'end': 2, 'chord': 'F:maj'}])
        self.studio.result_identity = self.studio.source_identity(self.studio.source)
        self.studio.state['result'] = different
        self.assertEqual(self.practice.snapshot()['guide']['key'], 'C major')

    def test_invalid_persisted_records_do_not_open_external_owned_paths(self):
        saved = self.save()['saved']
        metadata = self.practice.records_root / (saved['id'] + '.json')
        row = json.loads(metadata.read_text())
        row['original']['owned'] = True
        metadata.write_text(json.dumps(row))
        _, next_practice = self.make_studio()
        self.assertEqual(next_practice.snapshot()['sessions'], [])
        with self.assertRaises(ValueError):
            next_practice.open({'id': saved['id']})

    def test_client_cannot_supply_recording_paths_or_analysis_identifiers(self):
        saved = self.save(original={'path': str(self.other)}, analysisId='a' * 64)
        row = self.practice.records[saved['saved']['id']]
        self.assertEqual(row['original']['path'], str(self.source))
        self.assertIsNone(row['analysisId'])
        self.assertIsNone(saved['guide'])

    def test_authentication_origin_and_mac_boundary(self):
        server = create_server(self.studio)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

        def request(path, body=None, token=True, origin=None):
            connection = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=5)
            headers = {'X-Blaze-Token': self.studio.token} if token else {}
            if origin:
                headers['Origin'] = origin
            payload = json.dumps(body) if body is not None else None
            connection.request('POST' if body is not None else 'GET', path, payload, headers)
            response = connection.getresponse()
            value = json.loads(response.read())
            connection.close()
            return response.status, value

        self.assertEqual(request('/api/practice', token=False)[0], 403)
        self.assertEqual(request('/api/practice', origin='https://untrusted.example')[0], 403)
        self.assertEqual(request('/api/practice')[0], 200)
        self.assertEqual(request('/api/practice-save', {'sourceRevision': 0})[0], 200)
        identity = self.practice.snapshot()['current']['id']
        self.assertEqual(request('/api/practice-open', {'id': identity})[0], 200)
        self.studio.presentation = 'desktop'
        self.assertEqual(request('/api/practice')[0], 404)
        self.assertEqual(request('/api/practice-save', {'sourceRevision': 0})[0], 404)


if __name__ == '__main__':
    unittest.main()
