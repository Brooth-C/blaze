"""Live Mac discovery through the same strict provider boundary as Explore.

Search checks only fetch metadata and artwork. With --playback, also verify
both playback modes on the Blender Foundation's Big Buck Bunny (CC BY 3.0)
in a disposable cache. No signed URLs, user queries or media enter the receipt.
"""
import argparse
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from music_studio.discovery import Discovery  # noqa: E402
from tools.build_macos_downloader import VERSIONS  # noqa: E402


def settle(catalogue, request, timeout=35):
    if request.get('status') == 'ready':
        return request
    identity = request['requestId']
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = catalogue.wait_status(identity)
        if result['status'] != 'pending':
            return result
    catalogue.cancel(identity)
    raise RuntimeError('The live request did not settle within its deadline.')


def check_playback(catalogue, tools, receipt):
    identity = 'YE7VzlLtp-4'
    linked = settle(catalogue, catalogue.request({
        'action': 'search', 'query': 'https://youtu.be/' + identity, 'filter': 'all', 'limit': 16}))
    if [item['id'] for item in linked['items']] != [identity]:
        raise RuntimeError(linked['error'] or 'The link resolved to a different recording.')
    receipt['linkResolved'] = True
    for mode in ('audio', 'video'):
        request = catalogue.prepare({'item': linked['items'][0], 'mode': mode})
        result = settle(catalogue, request, 135)
        if result['status'] != 'ready':
            receipt[mode] = {'verified': False, 'browserOption': result.get('openYouTube', False),
                             'error': result['error']}
            raise RuntimeError(result['error'])
        path, selected = catalogue.select(request['requestId'])
        if selected['id'] != identity:
            raise RuntimeError('The prepared recording did not match the selection.')
        probe = subprocess.run([str(tools / 'ffprobe'), '-v', 'error', '-show_streams',
                                '-of', 'json', str(path)], capture_output=True, check=True, timeout=15)
        codecs = {s['codec_type']: s['codec_name'] for s in json.loads(probe.stdout)['streams']}
        if codecs.get('audio') != 'aac' or (mode == 'video' and codecs.get('video') != 'h264'):
            raise RuntimeError('The downloaded recording lacks a compatible playback stream.')
        receipt['audioDownloaded'] = True
        receipt[mode] = {'verified': True, 'bytes': path.stat().st_size, 'codecs': codecs}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--tools', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--playback', action='store_true', help='Also download and probe the public test recording.')
    args = parser.parse_args()
    executable = args.tools / 'yt-dlp' if args.tools else Path(shutil.which('yt-dlp') or '')
    if not executable.is_file():
        raise RuntimeError('The tested downloader is missing.')
    tools = executable.absolute().parent
    version = subprocess.run([str(executable), '--version'], capture_output=True, text=True,
                             check=True, timeout=10).stdout.strip()
    if version != VERSIONS['yt-dlp']:
        raise RuntimeError('Live search must use the exact pinned downloader.')
    receipt = {'ok': False, 'downloader': version, 'live': True, 'audioDownloaded': False, 'checks': []}
    with tempfile.TemporaryDirectory(prefix='blaze-live-search-') as directory:
        catalogue = Discovery(Path(directory), tools, tools / 'ffmpeg', verify_playback=True)
        try:
            previous = None
            for scope in ('all', 'songs', 'videos'):
                started = time.perf_counter()
                result = settle(catalogue, catalogue.request({
                    'action': 'search', 'query': 'piano practice' if scope == 'videos' else 'acoustic piano', 'filter': scope, 'limit': 16}))
                elapsed = round((time.perf_counter()-started)*1000)
                worker = catalogue.catalogue.idle if catalogue.catalogue else None
                reused = worker is not None and worker is previous
                previous = worker
                count = len(result['items'])
                image_bytes = 0
                if result['status'] == 'ready' and count:
                    image_id = parse_qs(urlsplit(result['items'][0]['thumbnail']).query).get('id', [''])[0]
                    image, content_type = catalogue.image(image_id)
                    if content_type not in ('image/jpeg', 'image/png', 'image/webp'):
                        raise RuntimeError('Live thumbnail did not return an image.')
                    image_bytes = len(image)
                receipt['checks'].append({'filter': scope, 'status': result['status'], 'count': count,
                                          'searchMs': elapsed, 'helperReused': reused,
                                          'thumbnailBytes': image_bytes, 'error': result['error']})
            if args.playback:
                check_playback(catalogue, tools, receipt)
            receipt['ok'] = all(row['status'] == 'ready' and row['count'] > 0 and row['thumbnailBytes'] > 0 for row in receipt['checks'])
        finally:
            catalogue.close()
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(receipt, indent=2) + '\n', encoding='utf-8')
            print(json.dumps(receipt, indent=2))
    if not receipt['ok']:
        raise RuntimeError('The live YouTube provider search did not return usable recordings.')


if __name__ == '__main__':
    main()
