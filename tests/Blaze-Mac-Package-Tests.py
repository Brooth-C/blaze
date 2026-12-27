"""Real macOS binary, audio/video decoder and local download verification."""
from pathlib import Path
from functools import partial
from http.server import SimpleHTTPRequestHandler
import argparse
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import wave


def run(*command):
    return subprocess.run([str(c) for c in command], check=True, capture_output=True, text=True, timeout=180)


def fixture(path):
    rate = 22050
    with wave.open(str(path), 'wb') as output:
        output.setparams((1, 2, rate, 0, 'NONE', 'not compressed'))
        notes = [(60, 64, 67, 71), (57, 60, 64, 67), (62, 65, 69, 72), (55, 59, 62, 65)]
        for i in range(rate * 12):
            chord = notes[min(3, i // (3 * rate))]
            t = i / rate
            value = sum(math.sin(2 * math.pi * 440 * 2 ** ((note - 69) / 12) * t) for note in chord)
            output.writeframesraw(struct.pack('<h', int(value * 5000)))


def check_explore_playback(tools, work, port):
    """Test the actual selection and conversion pipeline with local media."""
    from music_studio.discovery import Discovery, normalize

    class FixtureDiscovery(Discovery):
        def _command(self, job, arguments, **kwargs):
            # Replace only the remote lookup. Keep the format selection,
            # ID receipt, downloader and FFmpeg exactly as shipped.
            assert arguments[-2:] == ['--', 'https://www.youtube.com/watch?v=abcdefghijk']
            return super()._command(job, arguments[:-2] + ['--load-info-json', str(source)], **kwargs)

    shutil.copy2(Path(__file__).parent / 'media/playback-avc-aac.mp4', work / 'sample.mp4')
    fixtures = {
        'audio': ('Advanced-chords.opus', dict(ext='opus', vcodec='none', acodec='opus'), {'aac'}),
        'video': ('sample.mp4', dict(ext='mp4', vcodec='avc1.42C01E', acodec='mp4a.40.2', height=90), {'aac', 'h264'}),
    }
    with tempfile.TemporaryDirectory(prefix='Blaze Explore ') as folder:
        source = Path(folder) / 'fixture.json'
        catalogue = FixtureDiscovery(Path(folder), tools, tools / 'ffmpeg', verify_playback=True)
        try:
            item = catalogue._public(normalize({'id': 'abcdefghijk', 'title': 'Playback test'}))
            for mode, (file, attrs, expected) in fixtures.items():
                stream = dict(format_id='1', url=f'http://127.0.0.1:{port}/{file}', **attrs)
                source.write_text(json.dumps(dict(id=item['id'], title=item['title'],
                                                   webpage_url=item['url'], formats=[stream])))
                request = catalogue.prepare({'item': item, 'mode': mode})['requestId']
                assert catalogue.jobs[request]['done'].wait(60), 'Playback preparation timed out'
                result = catalogue.status(request)
                assert result['status'] == 'ready', result
                media, selected = catalogue.select(request)
                assert selected['id'] == item['id']
                probe = run(tools / 'ffprobe', '-v', 'error', '-of', 'json', '-show_entries', 'stream=codec_name', media)
                assert {s['codec_name'] for s in json.loads(probe.stdout)['streams']} == expected, probe.stdout
        finally:
            catalogue.close()


def packaged_metal_timing(log):
    """Require real inference on the non-silent Practice fixture in this launch."""
    prefix = 'BLAZE_SEPARATION_TIMING '
    rows = [line[len(prefix):] for line in log.splitlines() if line.startswith(prefix)]
    assert len(rows) == 1, f'Expected one packaged piano separation, found {len(rows)}.'
    timing = json.loads(rows[0])
    assert isinstance(timing, dict) and timing.get('backend') == 'mlx-metal', timing
    assert timing.get('completed') is True and timing.get('metal_mask') is True, timing
    assert timing.get('band_groups') == 10, timing
    if timing.get('fused_residual_norm') is not True:
        assert timing.get('fused_residual_norm') is False and timing.get('residual_norm_fallback'), timing
    chunks, silent = timing.get('completed_chunks'), timing.get('silent_chunks')
    assert type(chunks) is int and type(silent) is int and 0 <= silent < chunks, timing
    seconds = timing.get('inference_seconds')
    assert type(seconds) in (int, float) and math.isfinite(seconds) and seconds > 0, timing
    peak = timing.get('process_lifetime_peak_allocated_bytes')
    assert type(peak) is int and peak > 0, timing
    return timing


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--app', type=Path, required=True)
    parser.add_argument('--work', type=Path, required=True)
    parser.add_argument('--arch', choices=('arm64', 'x86_64'), required=True)
    args = parser.parse_args()
    app, work = args.app.resolve(), args.work.resolve()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from tools.build_macos_downloader import VERSIONS
    work.mkdir(parents=True, exist_ok=True)
    resources = app / 'Contents/Resources'
    # PyInstaller macOS layout preserves the binary/data symlinks in Resources.
    tools = resources / 'bin'
    decoder = tools / 'ffmpeg'
    assert args.arch in run('/usr/bin/lipo', '-archs', app / 'Contents/MacOS/Blaze').stdout
    run('/usr/bin/codesign', '--verify', '--deep', '--strict', app)
    env = os.environ.copy()
    if args.arch == 'arm64':
        library = app / 'Contents/Frameworks/music_studio/libblaze_chords.dylib'
        assert run('/usr/bin/lipo', '-archs', library).stdout.strip() == 'arm64'
        run('/usr/bin/codesign', '--verify', '--strict', library)
        env['BLAZE_REQUIRE_NATIVE_CHORDS'] = '1'
    for name in ('ffmpeg', 'ffprobe'):
        version = run(tools / name, '-version').stdout
        assert '--disable-gpl' in version and '--disable-nonfree' in version
    assert run(tools / 'node', '--version').stdout.strip() == 'v22.20.0'
    manifest = resources / 'licenses/External-tools/Blaze-downloader-manifest.json'
    assert json.loads(manifest.read_text())['packages'] == VERSIONS
    assert run(tools / 'yt-dlp', '--version').stdout.strip() == VERSIONS['yt-dlp']
    audio = work / 'Advanced-chords.wav'
    fixture(audio)
    for suffix, codec in [('mp3', 'libmp3lame'), ('m4a', 'aac'), ('flac', 'flac'), ('ogg', 'libvorbis'), ('opus', 'libopus')]:
        target = audio.with_suffix('.' + suffix)
        run(decoder, '-y', '-v', 'error', '-i', audio, '-c:a', codec, target)
        run(decoder, '-v', 'error', '-i', target, '-f', 'null', '-')
    video = work / '4K-local.mov'
    run(decoder, '-y', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=black:s=3840x2160:r=1:d=1',
        '-i', audio, '-c:v', 'png', '-c:a', 'aac', '-shortest', video)
    probe = json.loads(run(tools / 'ffprobe', '-v', 'error', '-show_streams', '-of', 'json', video).stdout)
    assert any(s.get('width') == 3840 and s.get('height') == 2160 for s in probe['streams'])
    run(decoder, '-v', 'error', '-i', video, '-vn', '-f', 'null', '-')
    binary = app / 'Contents/MacOS/Blaze'
    result_path = work / 'package-analysis.json'
    run(binary, audio, '--self-test', result_path)
    result = json.loads(result_path.read_text())
    assert result['chords'] and result_path.with_suffix('.csv').is_file()
    assert 'Ensemble' in str(result['model'])
    # Exercise the real packaged downloader, decoder and output path without
    # relying on a third-party site's uptime, accounts or anti-bot policy.
    from music_studio.server import LoopbackHTTPServer
    server = LoopbackHTTPServer(('127.0.0.1', 0), partial(SimpleHTTPRequestHandler, directory=str(work)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        output = work / 'downloaded.wav'
        run(tools / 'yt-dlp', '--no-update', '--no-playlist', '--ffmpeg-location', tools,
            '-x', '--audio-format', 'wav', '-o', output, f'http://127.0.0.1:{server.server_port}/{audio.name}')
        assert output.is_file() and output.stat().st_size > 100
        check_explore_playback(tools, work, server.server_port)
    finally:
        server.shutdown()
        server.server_close()
    receipt_path = work / 'native-ui.json'
    preview = work / 'ui-smoke-data/downloads/blaze-video-fixture.mp4'
    preview.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(Path(__file__).parent / 'media/playback-avc-aac.mp4', preview)
    artwork = work / 'ui-smoke-data/discovery-fixtures'
    artwork.mkdir(parents=True, exist_ok=True)
    source_artwork = Path(__file__).resolve().parents[1] / 'android/app/src/main/res/drawable-nodpi'
    for name in ('piano', 'acoustic', 'jazz', 'sunset'):
        shutil.copy2(source_artwork / ('discovery_' + name + '.png'), artwork / (name + '.png'))
    process = subprocess.Popen([str(binary), str(audio), '--ui-smoke', str(receipt_path)], env=env)
    try:
        process.wait(timeout=960)
    except subprocess.TimeoutExpired:
        process.kill()
        raise
    receipt = json.loads(receipt_path.read_text())
    print(json.dumps(receipt, indent=2), flush=True)
    log_path = work / 'ui-smoke-data/desktop.log'
    log = log_path.read_text(encoding='utf-8') if log_path.is_file() else ''
    if process.returncode != 0:
        print(log[-6000:], flush=True)
    assert process.returncode == 0, receipt
    assert receipt['ok'], receipt
    if args.arch == 'arm64':
        assert 'BLAZE_CHORD_DECODER rust' in log.splitlines(), 'Practice did not run the packaged Rust decoder.'
        print('Packaged Practice used the signed arm64 Rust chord decoder.', flush=True)
    assert receipt['updates']['installed'] and receipt['updates']['signed_updates'], receipt
    assert receipt['chords_first']['visible_while_rhythm_running'] and receipt['chords_first']['playback_available'], receipt
    assert receipt['chords_first']['first_visible_seconds'] < receipt['chords_first']['complete_seconds'], receipt
    navigation = receipt['native_navigation']
    assert navigation['installed'] and navigation['web_navigation'] and navigation['roundtrip'], receipt
    assert all(receipt['layout'].values()), receipt
    assert receipt['exports']['separateWavsInZip'], receipt
    assert receipt['transpose']['samePlayer'] and receipt['transpose']['audioUnchanged'] and receipt['transpose']['transpose'] == 1, receipt
    for retired in ('mac-studio.js', 'mac-logic-live.js', 'mac-harmony.js', 'mac-logic-preview.html', 'reference-timeline.css'):
        assert not (resources / 'music_studio/web' / retired).exists(), retired
    assert receipt['quick_chords']['saved'] and receipt['quick_chords']['events'] > 0, receipt
    assert all(receipt['background_tasks'][key] for key in ('navigation', 'fixture_search', 'chord_analysis', 'separation_active_at_analysis_start')), receipt
    assert receipt['piano']['real_model'] and receipt['piano']['native_playback'], receipt
    practice = receipt['practice']
    assert practice['default'] and practice['singlePlayer'] and practice['pitchPreserved'] and practice['advancedRemoved'], receipt
    assert practice['loopEnabled'] and practice['rate'] == .75 and practice['sessionId'], receipt
    assert practice['modes'] == ['original', 'piano', 'backing'], receipt
    from music_studio.native_piano_assets import HEAD, CHECKPOINT_SHA
    assert receipt['piano']['model'] == 'Mega53 native acoustic piano', receipt
    assert receipt['piano']['head_sha256'] == HEAD['sha256'], receipt
    from music_studio.piano_backend import selected_piano_backend
    expected_backend = selected_piano_backend()
    assert receipt['piano']['backend'] == expected_backend, receipt
    if expected_backend == 'mlx':
        from music_studio.mlx_piano_assets import WEIGHTS
        assert receipt['piano']['mlx_weights_sha256'] == WEIGHTS['sha256'], receipt
        receipt['piano']['execution'] = packaged_metal_timing(log)
    assert receipt['piano']['checkpoint_sha256'] == CHECKPOINT_SHA, receipt
    print(json.dumps({'architecture': args.arch, 'checks': 'native launch, ensemble, edits/exports, 6 audio formats, 4K decode, download, Cocoa playback/seek/layout', 'ui': receipt}, indent=2))
    # Let the remote desktop screenshot finish writing before artifact upload.
    assert receipt_path.with_suffix('.png').stat().st_size > 100
    time.sleep(.1)


if __name__ == '__main__':
    main()
