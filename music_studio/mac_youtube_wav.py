"""Single-recording YouTube WAV transfers for the Mac Practice library."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import wave

from .discovery import MAX_MEDIA, ProviderError, _youtube_link


def _decode(manager, job, source, target):
    # Only decode a regular, verified local cache file. A zero-pitch export
    # needs neither a second provider request nor time stretching.
    with subprocess.Popen([str(manager.ffmpeg), '-nostdin', '-v', 'error', '-protocol_whitelist', 'file,pipe',
                           '-i', str(source), '-map', '0:a:0', '-vn', '-c:a', 'pcm_s16le',
                           '-fs', str(MAX_MEDIA), str(target)], stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
        try:
            while process.poll() is None:
                manager._check(job)
                if time.monotonic() >= job['deadline']:
                    raise ProviderError('WAV conversion timed out. Try a shorter recording.')
                job['cancel'].wait(.05)
            if process.returncode:
                raise ProviderError('Could not convert the saved recording to WAV.')
        finally:
            if process.poll() is None:
                process.kill()


def _verify(path):
    if not path.is_file() or path.is_symlink() or not 44 < path.stat().st_size < MAX_MEDIA:
        raise ProviderError('WAV export failed or exceeded 512 MB. Try a shorter recording.')
    try:
        with wave.open(str(path), 'rb') as stream:
            if stream.getnframes() < 1:
                raise wave.Error()
            stream.setpos(stream.getnframes() - 1)
            if len(stream.readframes(1)) != stream.getsampwidth() * stream.getnchannels():
                raise wave.Error()
    except (EOFError, wave.Error):
        raise ProviderError('The WAV recording is incomplete. Try again.') from None


def _transfer(manager, job, video, output):
    with manager.lock:
        known = manager.issued.get(('video', video)) or manager.issued.get(('song', video))
        title = known['title'] if known else 'YouTube'
        cached = manager._cached(video, 'wav')
        local = manager._cached(video, 'audio') or manager._cached(video, 'video')
    with tempfile.TemporaryDirectory(prefix='prepare-', dir=manager.cache_directory) as folder:
        workspace = Path(folder)
        target = workspace / 'selected.wav'
        if cached:
            target = cached
        elif local:
            _decode(manager, job, local, target)
        else:
            args = ['--format', 'bestaudio/best', '--max-filesize', str(MAX_MEDIA),
                    '--ffmpeg-location', str(manager.ffmpeg), '--output', str(workspace / 'selected.%(ext)s'),
                    '--no-part', '--extract-audio', '--audio-format', 'wav', '--no-simulate',
                    '--print', 'after_move:%(id)s', '--print', 'after_move:%(title)j',
                    '--', 'https://www.youtube.com/watch?v=' + video]
            raw = manager._command(job, args, seconds=120, workspace=workspace, output_limit=65536)
            receipt = raw.decode('utf-8').splitlines()
            if len(receipt) != 2 or receipt[0] != video:
                raise ProviderError('The downloaded recording did not match your selection.')
            title = json.loads(receipt[1])
        manager._check(job)
        _verify(target)
        title = re.sub(r'[/\\:\x00-\x1f]', '_', str(title)).strip('. ')[:100] or 'YouTube'
        # Use a basename short enough even for multi-byte titles.
        title = title.encode()[:200].decode('utf-8', 'ignore')
        name = f'{title} [{video}].wav'
        with tempfile.TemporaryDirectory(prefix='.blaze-', dir=output) as staging:
            staged = Path(staging) / 'audio.temp.wav'
            with target.open('rb') as incoming, staged.open('xb') as outgoing:
                while chunk := incoming.read(1024 * 1024):
                    manager._check(job)
                    outgoing.write(chunk)
            manager._check(job)
            # Never overwrite an existing recording, including a file with a
            # manually edited name. Publish only once the entire WAV is ready.
            for index in range(1, 1001):
                destination = output / (name if index == 1 else f'{title} [{video}] ({index}).wav')
                try:
                    os.link(staged, destination)
                    break
                except FileExistsError:
                    continue
            else:
                raise ProviderError('Choose another download folder.')
        if not cached and not local:
            # The user already has a complete export. Cache maintenance failures
            # must not turn a successful save into a failed download.
            try:
                with manager.lock:
                    retained = manager._playback_path(video, 'wav')
                    target.replace(retained)
                    manager._prune(retained)
            except OSError:
                pass
        return {'savedFile': destination.name, 'progress': 'Complete'}


def download(manager, url, output, tracker, identity, saved, cancelled):
    """Run on the download worker. Never replace the active playback selection."""
    try:
        video = _youtube_link(url)
    except ValueError:
        video = None
    if not video:
        return False
    tracker.update_job(identity, status='downloading', phase='Preparing WAV')
    try:
        request = manager._new('wav', lambda job: _transfer(manager, job, video, output))
        while True:
            if cancelled():
                manager.cancel(request['requestId'])
            result = manager.wait_status(request['requestId'])
            if result['status'] != 'pending':
                break
            tracker.update_job(identity, phase=result['progress'])
        if result['status'] == 'ready':
            with tracker.lock:
                saved[identity] = result['savedFile']
                tracker.update_job(identity, title=result['savedFile'], phase='Complete', status='done', progress=100)
        elif result['status'] == 'cancelled':
            tracker.update_job(identity, status='cancelled')
        else:
            tracker.update_job(identity, status='failed', error=result['error'])
    except (OSError, ValueError, RuntimeError):
        tracker.update_job(identity, status='failed', error='Could not save WAV. Check your downloads folder and try again.')
    return True
