"""Anonymous desktop catalogue and bounded, explicitly selected playback cache.

The packaged downloader is the provider boundary: listing never resolves or
fetches every recording. Only an explicit preparation downloads a playable copy.
The web renderer receives opaque local image identifiers and local media only.
"""
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
import itertools
import hashlib
import json
import math
from pathlib import Path
import re
import secrets
import shutil
import os
import ssl
import signal
from stat import S_ISREG
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler, HTTPSHandler
from urllib.error import HTTPError

_VIDEO = re.compile(r'^[A-Za-z0-9_-]{11}$')
_CHANNEL = re.compile(r'^UC[A-Za-z0-9_-]{22}$')
_COLLECTION = re.compile(r'^[A-Za-z0-9_-]{6,128}$')
_IMAGES = {'i.ytimg.com', 'i9.ytimg.com', 'yt3.ggpht.com', 'lh3.googleusercontent.com', 'yt3.googleusercontent.com'}
_SOURCE_HOSTS = {'www.youtube.com', 'youtube.com', 'music.youtube.com', 'youtu.be'}
MAX_MEDIA = 512 * 1024 * 1024
MAX_CACHE = 1024 * 1024 * 1024
MAX_PLAYBACK_FILES = 6

def _text(value, limit):
    if not isinstance(value, str):
        return ''
    return ''.join(' ' if ord(char) < 32 or ord(char) == 127 else char for char in value).strip()[:limit]

def _https(value, hosts=None, stream=False):
    if not isinstance(value, str) or len(value) > (16384 if stream else 8192) or any(ord(c) < 32 for c in value):
        return ''
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or '').lower()
        if parsed.scheme != 'https' or not host or parsed.username or parsed.password or parsed.port is not None:
            return ''
        if hosts is not None and host not in hosts:
            return ''
        if stream and not (host == 'googlevideo.com' or host.endswith('.googlevideo.com')):
            return ''
        return value
    except ValueError:
        return ''

def _duration(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and 0 <= value <= 604800:
        return round(value * 1000)
    return -1

def _thumbnail(entry, identity='', video=False):
    candidates = entry.get('thumbnails') or []
    if isinstance(candidates, list):
        for candidate in sorted((c for c in candidates if isinstance(c, dict)),
                                key=lambda c: abs((c.get('width') or 320) - 320) if isinstance(c.get('width'), (int, float)) else 0):
            url = _https(candidate.get('url'), _IMAGES)
            if url:
                return url
    image = _https(entry.get('thumbnail'), _IMAGES)
    if image:
        return image
    return f'https://i.ytimg.com/vi/{identity}/mqdefault.jpg' if video else ''

def normalize(entry, scope='all', strict_identity=False):
    """Normalize flat provider entries without performing further extraction."""
    if not isinstance(entry, dict):
        return None
    candidate = _https(entry.get('webpage_url') or entry.get('url'), _SOURCE_HOSTS)
    identity = str(entry.get('id') or '')
    parsed = urlsplit(candidate) if candidate else None
    if parsed and parsed.hostname == 'youtu.be':
        identity = parsed.path.strip('/')
    elif parsed and parsed.path == '/watch':
        identity = (parse_qs(parsed.query).get('v') or [identity])[0]
    if strict_identity and _VIDEO.fullmatch(str(entry.get('id') or '')) and identity != str(entry['id']):
        return None
    kind = entry.get('_blaze_kind')
    if parsed and parsed.path == '/playlist':
        identity = (parse_qs(parsed.query).get('list') or [''])[0]
        if not _COLLECTION.fullmatch(identity):
            return None
        kind = 'playlist'; candidate = 'https://www.youtube.com/playlist?' + urlencode({'list': identity})
    elif _VIDEO.fullmatch(identity):
        kind = 'song' if scope == 'songs' or kind == 'song' else 'video'
        candidate = f'https://www.youtube.com/watch?v={identity}'
    elif _CHANNEL.fullmatch(identity):
        kind = 'artist'
        candidate = f'https://www.youtube.com/channel/{identity}'
    elif parsed and '/channel/' in parsed.path:
        identity = parsed.path.rstrip('/').rsplit('/', 1)[-1]
        if not _CHANNEL.fullmatch(identity):
            return None
        kind = 'artist'; candidate = f'https://www.youtube.com/channel/{identity}'
    elif parsed and parsed.path.startswith('/browse/'):
        identity = parsed.path.rstrip('/').rsplit('/', 1)[-1]
        if _CHANNEL.fullmatch(identity):
            kind = 'artist'; candidate = f'https://www.youtube.com/channel/{identity}'
        elif identity.startswith('VL') and _COLLECTION.fullmatch(identity[2:]):
            identity = identity[2:]; kind = 'playlist'
            candidate = 'https://www.youtube.com/playlist?' + urlencode({'list': identity})
        elif identity.startswith('MPRE') and _COLLECTION.fullmatch(identity):
            kind = 'album'; candidate = f'https://music.youtube.com/browse/{identity}'
        else:
            return None
    else:
        return None
    if not candidate or kind not in ('song', 'video', 'artist', 'playlist', 'album'):
        return None
    title = _text(entry.get('title') or entry.get('channel') or entry.get('uploader'), 300)
    if not title:
        return None
    creator = _text(entry.get('artist') or entry.get('channel') or entry.get('uploader') or entry.get('creator'), 200)
    item = {'id': identity, 'kind': kind, 'title': title, 'creator': creator,
            'url': candidate, 'thumbnail': _thumbnail(entry, identity, kind in ('song', 'video')),
            'durationMs': _duration(entry.get('duration')), 'localJobId': ''}
    views = entry.get('view_count')
    if type(views) is int and 0 <= views <= 10**15:
        item['viewCount'] = views
    published = _text(entry.get('upload_date'), 8)
    if re.fullmatch(r'\d{8}', published):
        item['publishedDate'] = published
    description = _text(entry.get('description'), 280)
    if description:
        item['description'] = description
    return item

def _recommendation_plan(history, lane):
    """Rank local listening signals; send only small search terms to YouTube."""
    artists, heard, titles = {}, set(), []
    for index, row in enumerate(history[:30]):
        if not isinstance(row, dict) or not _VIDEO.fullmatch(str(row.get('id') or '')):
            continue
        heard.add(row['id'])
        creator, title = _text(row.get('creator'), 120), _text(row.get('title'), 120)
        plays = row.get('plays', 0)
        plays = min(20, max(0, plays)) if type(plays) is int else 0
        weight = 1 / (index + 1) + plays * .15 + (1.5 if row.get('favorite') is True else 0)
        if creator:
            key = creator.casefold()
            previous = artists.get(key, (creator, 0))
            artists[key] = (creator, previous[1] + weight)
        elif title:
            titles.append(title)
    ranked = sorted(artists.values(), key=lambda artist: artist[1], reverse=True)
    suffix = ' official music video' if lane == 'videos' else ' songs'
    queries = [name + suffix for name, _weight in ranked[:2]]
    if not queries and titles:
        queries.append(titles[0] + ' music')
    # Anonymous discovery, not a claim to reproduce a signed-in YouTube feed or chart.
    year = time.gmtime().tm_year
    general = [f'popular music {year}', f'new songs {year}', 'popular international songs']
    queries.append(general[int(time.time() // 86400) % len(general)] + (' official music video' if lane == 'videos' else ''))
    if len(queries) == 1:
        queries.append(general[(int(time.time() // 86400) + 1) % len(general)])
    return queries[:3], heard

class Cancelled(Exception):
    pass


class ProviderError(Exception):
    """Only fixed, public messages may cross the local HTTP boundary."""


class SearchUnavailable(ProviderError):
    """A failed catalogue endpoint where the other YouTube catalogue may work."""


def _provider_error(diagnostic):
    # Never return the downloader's stderr. It can contain signed URLs, local
    # paths, and the user's search terms.
    text = diagnostic.decode('utf-8', 'replace').casefold()
    if 'certificate_verify_failed' in text or 'certificate verify failed' in text:
        return ProviderError('Could not verify the YouTube certificate. Check your date and network settings.')
    if 'proxyerror' in text or 'tunnel connection failed' in text:
        return ProviderError('The network proxy could not reach YouTube. Check your proxy settings.')
    if 'http error 429' in text or 'rate-limit' in text:
        return ProviderError('YouTube is limiting requests. Wait a few minutes and try again.')
    if 'not a bot' in text or 'verify you are human' in text:
        return ProviderError('YouTube needs verification on this connection. Blaze cannot use your browser sign-in.')
    if 'private video' in text:
        return ProviderError('This video is private. Check access in YouTube.')
    if 'confirm your age' in text or 'age-restricted' in text:
        return ProviderError('YouTube requires age verification for this recording.')
    if 'sign in' in text or 'login required' in text:
        return ProviderError('YouTube requires sign-in for this request. Blaze uses public access only.')
    if 'requested format is not available' in text or 'no video formats' in text:
        return ProviderError('YouTube did not offer a playable format. Try another recording.')
    if 'video unavailable' in text or 'not available in your country' in text:
        return ProviderError('This recording is unavailable on YouTube.')
    if 'http error 403' in text:
        return ProviderError('YouTube declined the request. Try another recording or retry later.')
    if 'timed out' in text or 'timeout' in text:
        return SearchUnavailable('YouTube took too long to respond. Try again.')
    return SearchUnavailable('Could not reach YouTube. Check your connection and try again.')


def _youtube_link(query):
    """Recognize single recordings only. Never forward raw links or tracking parameters."""
    url = _https(query, _SOURCE_HOSTS | {'m.youtube.com'})
    if not url:
        return None
    parsed = urlsplit(url)
    if parsed.hostname == 'youtu.be':
        identity = parsed.path.strip('/')
    elif parsed.path == '/watch':
        ids = parse_qs(parsed.query).get('v', [])
        identity = ids[0] if len(ids) == 1 else ''
    elif parsed.path.startswith(('/shorts/', '/live/', '/embed/')):
        identity = parsed.path.split('/', 2)[2].rstrip('/')
    else:
        return None
    if not _VIDEO.fullmatch(identity):
        raise ValueError('Enter a YouTube link for one recording.')
    return identity


def _workspace_size(directory):
    # yt-dlp and FFmpeg rename fragments and remove merge inputs while we poll.
    total = 0
    for path in directory.iterdir():
        try:
            total += path.stat().st_size
        except FileNotFoundError:
            continue
    return total


class ImageRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, newurl):
        if not _https(newurl, _IMAGES):
            raise ValueError('Image redirect unavailable.')
        return super().redirect_request(request, fp, code, message, headers, newurl)


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def canonical_item(value, playable=False):
    if not isinstance(value, dict):
        raise ValueError('Choose a catalogue item.')
    kind = value.get('kind')
    normalized = normalize({'id': value.get('id'), '_blaze_kind': kind,
                            'url': value.get('url'), 'title': value.get('title'),
                            'artist': value.get('creator'), 'thumbnail': value.get('thumbnail'),
                            'view_count': value.get('viewCount'), 'upload_date': value.get('publishedDate'),
                            'description': value.get('description'),
                            'duration': (value.get('durationMs', -1) / 1000
                                         if type(value.get('durationMs')) in (int, float) else -1)},
                           'songs' if kind == 'song' else 'all')
    if not normalized or normalized['kind'] != kind or playable and kind not in ('song', 'video'):
        raise ValueError('Choose a supported catalogue item.')
    return normalized


class Discovery:
    def __init__(self, directory, tools, ffmpeg, verify_playback=False, download_directory=None):
        self.directory = Path(directory) / 'discovery'
        self.directory.mkdir(parents=True, exist_ok=True)
        self.cache_directory = self.directory / 'playback'
        self.cache_directory.mkdir(exist_ok=True)
        self.art_directory = self.directory / 'artwork'
        self.art_directory.mkdir(exist_ok=True)
        self.tools, self.ffmpeg = Path(tools), Path(ffmpeg)
        self.verify_playback, self.latest_prepare = verify_playback, None
        self.download_directory = Path(download_directory).resolve() if verify_playback and download_directory else None
        self.catalogue = None
        if verify_playback and sys.platform == 'darwin' and (
                getattr(sys, 'frozen', False) or self.tools.parent.name == 'Resources'):
            from .mac_catalogue import Catalogue
            self.catalogue = Catalogue()
        self.playback_order_path = self.directory / 'playback-order'
        self.playback_order = self._load_playback_order() if verify_playback else []
        self.lock = threading.RLock()
        self.jobs, self.metadata, self.images = OrderedDict(), OrderedDict(), OrderedDict()
        self.pictures, self.issued = OrderedDict(), OrderedDict()
        self.image_fallbacks = {}
        self.image_requests = {}
        self.https_context = None
        self.https_context_lock = threading.Lock()
        self.tls_lock = threading.Lock()
        self.tls_folder = None
        self.tls_file = None
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix='BlazeCatalogue')
        self.player_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='BlazePrepare')
        self.closed, self.pinned, self.epoch, self.profile_epoch = False, None, 0, 0
        self.profile_path = self.directory / 'history.json'
        self.profile = []
        try:
            value = json.loads(self.profile_path.read_text(encoding='utf-8')) if self.profile_path.stat().st_size <= 65536 else []
            if isinstance(value, list):
                for row in value[:30]:
                    try:
                        item = canonical_item(row, True)
                        item['plays'] = min(1000, max(1, int(row.get('plays', 1))))
                        self.profile.append(item)
                    except (ValueError, TypeError):
                        pass
        except (OSError, ValueError, TypeError):
            pass
        for row in self.profile:
            self.issued[(row['kind'], row['id'])] = dict(row)
        # Interrupted preparations are never playable or retained on restart.
        for child in self.cache_directory.iterdir():
            if child.is_dir() and child.name.startswith('prepare-') and not child.is_symlink():
                shutil.rmtree(child, ignore_errors=True)
        self._prune()

    def _executable(self):
        result = self.tools / ('yt-dlp.exe' if sys.platform == 'win32' else 'yt-dlp')
        if not result.is_file():
            raise ValueError('The downloader is missing. Reinstall the complete Blaze app.')
        return result

    def _new(self, kind, work):
        with self.lock:
            if self.closed:
                raise ValueError('Blaze is closing.')
            active = sum(job['kind'] == kind and job['status'] == 'pending' for job in self.jobs.values())
            if active >= (3 if kind == 'metadata' else 2):
                raise ValueError('A request is already running. Cancel it and try again.')
            identity = secrets.token_urlsafe(18)
            job = {'id': identity, 'kind': kind, 'status': 'pending', 'items': [], 'error': '',
                   'progress': 'Finding recordings…' if kind == 'metadata' else 'Preparing playback on this device…',
                   'cancel': threading.Event(), 'process': None,
                   'done': threading.Event(),
                   'deadline': time.monotonic() + (25 if kind == 'metadata' else 125)}
            self.jobs[identity] = job
            if kind == 'prepare':
                self.latest_prepare = identity
            for key in list(self.jobs):
                if len(self.jobs) <= 24:
                    break
                if self.jobs[key]['status'] != 'pending':
                    del self.jobs[key]
            if kind == 'wav':
                job['progress'] = 'Preparing WAV…'
            pool = self.pool if kind == 'metadata' else self.player_pool
            job['future'] = pool.submit(self._run, job, work)
            return dict(requestId=identity, **({'canWait': True} if self.verify_playback and kind == 'metadata' else {}))

    def _run(self, job, work):
        try:
            self._check(job)
            value = work(job)
            with self.lock:
                self._check(job)
                job.update(value, status='ready', error='')
        except Cancelled:
            with self.lock:
                job.update(status='cancelled', error='Request cancelled.')
        except ProviderError as error:
            with self.lock:
                job.update(status='failed', error=str(error))
        except Exception:
            with self.lock:
                job.update(status='failed', error=('Could not prepare WAV. Check the recording and available disk space.'
                                                  if job['kind'] == 'wav' else
                                                  'Playback could not be prepared. Try another recording or check your connection.'
                                                  if job['kind'] == 'prepare' else
                                                  'Could not reach the media service. Check your connection and try again.'))
        finally:
            job['done'].set()

    def _check(self, job):
        if self.closed or job['cancel'].is_set():
            raise Cancelled()

    def _stop_process(self, process):
        if process is None or process.poll() is not None:
            return
        try:
            if sys.platform == 'win32':
                subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=5,
                               creationflags=subprocess.CREATE_NO_WINDOW)
            else:
                import os
                os.killpg(process.pid, signal.SIGKILL)
        except (OSError, subprocess.SubprocessError):
            try:
                process.kill()
            except OSError:
                pass

    def _tls_environment(self, job):
        """Export native roots once per Mac catalogue lifetime, not per query."""
        if not self.verify_playback or sys.platform != 'darwin' or os.environ.get('SSL_CERT_FILE'):
            return None
        while not self.tls_lock.acquire(timeout=.05):
            self._check(job)
        try:
            self._check(job)
            if self.tls_file is None:
                roots = subprocess.run(['/usr/bin/security', 'find-certificate', '-a', '-p',
                    '/System/Library/Keychains/SystemRootCertificates.keychain'],
                    check=True, capture_output=True, timeout=15)
                self._check(job)
                # Validate the PEM before handing it to a child OpenSSL runtime.
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                context.load_verify_locations(cadata=roots.stdout.decode('ascii'))
                folder = tempfile.TemporaryDirectory(prefix='tls-', dir=self.directory)
                target = Path(folder.name) / 'system-roots.pem'
                try:
                    target.write_bytes(roots.stdout)
                except OSError:
                    folder.cleanup()
                    raise
                self.tls_folder, self.tls_file = folder, target
            return dict(os.environ, SSL_CERT_FILE=str(self.tls_file))
        finally:
            self.tls_lock.release()

    def _command(self, job, arguments, seconds=20, workspace=None, output_limit=1024 * 1024):
        """Never shell out, expose provider errors, or accumulate unlimited output."""
        retries = '1' if self.verify_playback and workspace else '0'
        command = [str(self._executable()), '--ignore-config', '--no-cache-dir', '--quiet', '--no-warnings',
                   '--no-progress', '--no-call-home', '--socket-timeout', '8', '--retries', retries,
                   '--extractor-retries', retries, '--no-playlist']
        node = self.tools / ('node.exe' if sys.platform == 'win32' else 'node')
        if node.is_file():
            command += ['--js-runtimes', 'node:' + str(node)]
        # A flat listing can legitimately include a bounded playlist.
        command += arguments
        kwargs = {'start_new_session': True} if sys.platform != 'win32' else {
            'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
        environment = self._tls_environment(job)
        if environment is not None:
            kwargs['env'] = environment
        self._check(job)
        with tempfile.TemporaryFile(dir=self.directory) as output, tempfile.TemporaryFile(dir=self.directory) as errors:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output,
                                       stderr=errors if self.verify_playback else subprocess.DEVNULL, **kwargs)
            with self.lock:
                job['process'] = process
            deadline = min(time.monotonic() + seconds, job['deadline'])
            try:
                while process.poll() is None:
                    self._check(job)
                    if time.monotonic() >= deadline:
                        raise SearchUnavailable('YouTube took too long to respond. Try again.')
                    if output.tell() > output_limit or errors.tell() > 65536:
                        raise ValueError('Request returned too much data.')
                    if workspace:
                        total = _workspace_size(workspace)
                        with self.lock:
                            action = 'Preparing WAV' if job.get('kind') == 'wav' else 'Preparing playback on this device'
                            job['progress'] = f'{action}… {total // (1024 * 1024)} MB'
                        if total > MAX_MEDIA:
                            raise ProviderError('This recording exceeds the playback cache limit. Try a shorter one.')
                    job['cancel'].wait(.05)
                self._check(job)
                if process.returncode and self.verify_playback:
                    errors.seek(0)
                    raise _provider_error(errors.read(65536))
                if process.returncode or output.tell() > output_limit:
                    raise ValueError('Provider unavailable.')
                output.seek(0)
                return output.read(output_limit + 1)
            finally:
                self._stop_process(process)
                process.wait(timeout=5)
                with self.lock:
                    if job['process'] is process:
                        job['process'] = None

    def _query(self, job, target, scope, limit):
        info = None
        if self.catalogue and target.startswith(('ytsearch', 'https://music.youtube.com/search?',
                                                 'https://www.youtube.com/results?')):
            info = self.catalogue.query(self, job, target, limit)
        if info is None:
            raw = self._command(job, ['--flat-playlist', '--skip-download', '--dump-single-json',
                                      '--playlist-items', f'1:{limit}', '--yes-playlist', '--', target])
            info = json.loads(raw)
        if not isinstance(info, dict):
            raise SearchUnavailable('YouTube returned an incomplete response. Try again.')
        entries = info.get('entries') or [] if info.get('_type') in ('playlist', 'multi_video') else [info]
        found = OrderedDict()
        for row in itertools.islice(entries, limit):
            self._check(job)
            item = normalize(row, scope, strict_identity=self.verify_playback)
            if item:
                key = (item['kind'] if item['kind'] not in ('song', 'video') else 'video', item['id'])
                found.setdefault(key, item)
        return list(found.values())

    def _search(self, job, query, scope, limit):
        def music(section):
            return 'https://music.youtube.com/search?' + urlencode({'q': query}) + '#' + section

        if scope in ('artists', 'playlists'):
            params = {'search_query': query, 'sp': 'EgIQAg==' if scope == 'artists' else 'EgIQAw=='}
            return self._query(job, 'https://www.youtube.com/results?' + urlencode(params), scope, limit)
        standard = f'ytsearch{limit}:{query}'
        target = music('songs') if scope == 'songs' else standard
        if not self.verify_playback:
            return self._query(job, target, scope, limit)
        try:
            items = self._query(job, target, scope, limit)
            if items or scope != 'songs':
                return items
        except (SearchUnavailable, json.JSONDecodeError):
            # Keep the overall deadline and never retry an explicit denial.
            if time.monotonic() >= job['deadline']:
                raise
        self._check(job)
        alternate = standard if scope == 'songs' else music('videos')
        return self._query(job, alternate, scope, limit)

    def _lookup_video(self, job, identity, scope):
        if self.download_directory:
            from .mac_youtube_wav import saved_wav
            saved = saved_wav(self, identity)
            if saved:
                title = saved[0].stem.rsplit(' [' + identity + ']', 1)[0]
                return [normalize({'id': identity, 'title': title, 'creator': 'Saved on this Mac'},
                                  'songs', strict_identity=True)]
        # The public oEmbed endpoint only needs a video ID. Opening a link
        # should not negotiate media formats or start playback.
        url = 'https://www.youtube.com/watch?v=' + identity
        endpoint = 'https://www.youtube.com/oembed?' + urlencode({'url': url, 'format': 'json'})
        opener = build_opener(HTTPSHandler(context=self._https_context()), NoRedirects())
        self._check(job)
        try:
            with opener.open(endpoint, timeout=8) as response:
                raw = response.read(65537)
                if len(raw) > 65536 or response.headers.get_content_type() != 'application/json':
                    raise ProviderError('YouTube returned an invalid link preview.')
                info = json.loads(raw)
        except HTTPError as error:
            error.close()
            raise ProviderError('YouTube could not open this link. Check that the video is public.') from None
        self._check(job)
        if not isinstance(info, dict) or info.get('type') != 'video' or not _text(info.get('title'), 300):
            raise ProviderError('YouTube did not return a preview for this link.')
        item = normalize({'id': identity, 'url': url, 'title': info['title'],
                          'channel': info.get('author_name')}, scope, strict_identity=True)
        return [item]

    def _public(self, item):
        value = dict(item)
        with self.lock:
            value['profileEpoch'] = self.profile_epoch
            self.issued[(item['kind'], item['id'])] = dict(item)
            self.issued.move_to_end((item['kind'], item['id']))
            while len(self.issued) > 1024:
                self.issued.popitem(last=False)
        image = _https(item.get('thumbnail'), _IMAGES)
        if image:
            key = secrets.token_urlsafe(18)
            # Reuse a recent opaque mapping without disclosing the remote URL.
            with self.lock:
                key = next((key for key, url in self.images.items() if url == image), key)
                self.images[key] = image
                if item['kind'] in ('song', 'video'):
                    self.image_fallbacks[key] = f"https://i.ytimg.com/vi/{item['id']}/mqdefault.jpg"
                self.images.move_to_end(key)
                while len(self.images) > 512:
                    removed, _url = self.images.popitem(last=False)
                    self.pictures.pop(removed, None)
                    self.image_fallbacks.pop(removed, None)
            value['thumbnail'] = '/api/discovery-image?id=' + key
        else:
            value['thumbnail'] = ''
        return value

    def _issued(self, value, playable=False):
        item = canonical_item(value, playable)
        with self.lock:
            known = self.issued.get((item['kind'], item['id']))
            if not known:
                raise ValueError('Search for this recording again.')
            return dict(known)

    def request(self, body):
        if not isinstance(body, dict):
            raise ValueError('Choose a discovery action.')
        action = body.get('action')
        scope = body.get('filter', 'all')
        limit = body.get('limit', 24)
        if type(limit) is not int or not 1 <= limit <= 60 or scope not in ('all', 'songs', 'videos', 'artists', 'playlists'):
            raise ValueError('Choose a supported search filter and limit.')
        profile = []
        with self.lock:
            epoch = self.epoch
            profile_epoch = self.profile_epoch
        if action == 'search':
            query = body.get('query')
            if not isinstance(query, str) or not 1 <= len(query.strip()) <= 256 or any(ord(c) < 32 for c in query):
                raise ValueError('Enter a search between 1 and 256 characters.')
            query = query.strip()
            linked_id = _youtube_link(query) if self.verify_playback and scope in ('all', 'videos', 'songs') else None
            # Both filters use exactly the same video-only ytsearch and fallback.
            cache_scope = 'all' if self.verify_playback and scope == 'videos' else scope
            key = ('recording', cache_scope, linked_id) if linked_id else (action, cache_scope, query, limit)
        elif action == 'browse':
            item = self._issued(body.get('item'))
            if item['kind'] not in ('artist', 'playlist', 'album'):
                raise ValueError('Choose an artist, album or playlist.')
            target = item['url'] + ('/videos' if item['kind'] == 'artist' else '')
            scope = 'videos'
            key = (action, item['kind'], item['id'], limit)
        elif action == 'recommend':
            lane = body.get('lane', 'music')
            if lane not in ('music', 'videos'):
                raise ValueError('Choose music or video recommendations.')
            limit = min(limit, 18)
            with self.lock:
                profile = [dict(row) for row in self.profile]
            planned_queries, planned_heard = _recommendation_plan(profile, lane)
            key = (action, lane, tuple(planned_queries), tuple(sorted(planned_heard)), limit)
        else:
            raise ValueError('Choose a discovery action.')

        # The Mac client understands an immediate response. A warm search does
        # not need a worker slot, request ID, or a second polling round trip.
        if self.verify_playback and action == 'search':
            with self.lock:
                if self.closed:
                    raise ValueError('Blaze is closing.')
                cached = self.metadata.get(key)
                if cached and cached[0] > time.monotonic():
                    self.metadata.move_to_end(key)
                    return {'status': 'ready', 'items': [self._public(row) for row in cached[1]]}

        def work(job):
            cache_file = self.directory / ('catalogue-' + hashlib.sha256(repr((key, 'identity-v1') if self.verify_playback else key).encode()).hexdigest() + '.json')
            with self.lock:
                cached = self.metadata.get(key)
                if cached and cached[0] > time.monotonic():
                    self.metadata.move_to_end(key)
                    return {'items': [self._public(row) for row in cached[1]]}
            try:
                if time.time() - cache_file.stat().st_mtime < (21600 if action == 'recommend' else 120) and cache_file.stat().st_size <= 1048576:
                    rows = json.loads(cache_file.read_text())
                    items = [canonical_item(row) for row in rows[:limit]] if isinstance(rows, list) else []
                    if items:
                        if self.verify_playback:
                            remaining = (21600 if action == 'recommend' else 120) - (time.time() - cache_file.stat().st_mtime)
                            with self.lock:
                                if profile_epoch != self.profile_epoch or (epoch != self.epoch and action == 'recommend'):
                                    raise Cancelled()
                                self.metadata[key] = (time.monotonic() + remaining, items)
                                self.metadata.move_to_end(key)
                                while len(self.metadata) > 12:
                                    self.metadata.popitem(last=False)
                        return {'items': [self._public(row) for row in items]}
            except (OSError, ValueError, TypeError):
                pass
            if action == 'recommend':
                queries, heard = planned_queries, planned_heard
                buckets = []
                failure = None
                for term in queries:
                    self._check(job)
                    try:
                        buckets.append(self._search(job, term, 'videos' if lane == 'videos' else 'songs', 12))
                        # Render a useful first page without waiting for more searches.
                        useful = [row for row in buckets[-1] if row['kind'] in ('song', 'video') and
                                  (row['durationMs'] < 0 or 30000 <= row['durationMs'] <= 1800000)]
                        if (not profile and len({row['title'].casefold() for row in useful}) >= min(limit, 8) and
                                len({row['creator'].casefold() or row['id'] for row in useful}) >= min(limit, 4)):
                            break
                    except Cancelled:
                        raise
                    except ProviderError as error:
                        failure = error
                        break
                    except Exception:
                        continue
                items, seen, titles, creators = [], set(), set(), {}
                for candidates in itertools.zip_longest(*buckets):
                    for item in candidates:
                        if not item or item['kind'] not in ('song', 'video'):
                            continue
                        creator = item['creator'].casefold()
                        title = re.sub(r'[^\w]+', ' ', item['title'].casefold()).strip()
                        duration = item['durationMs']
                        if (item['id'] in seen or item['id'] in heard or title in titles or
                                creator and creators.get(creator, 0) >= 2 or duration >= 0 and not 30000 <= duration <= 1800000):
                            continue
                        items.append(item); seen.add(item['id']); titles.add(title)
                        creators[creator] = creators.get(creator, 0) + 1
                        if len(items) >= limit:
                            break
                    if len(items) >= limit:
                        break
                if not buckets:
                    if failure:
                        raise failure
                    raise ValueError('Provider unavailable.')
            elif action == 'search':
                items = (self._lookup_video(job, linked_id, scope) if linked_id
                         else self._search(job, query, scope, limit))
            else:
                items = self._query(job, target, scope, limit)
            self._check(job)
            if items:
                with self.lock:
                    # Recording a listen invalidates recommendations only. It
                    # must not cancel a search while another song is playing.
                    if profile_epoch != self.profile_epoch or (epoch != self.epoch and action == 'recommend'):
                        raise Cancelled()
                    temporary = cache_file.with_suffix('.' + secrets.token_hex(8) + '.tmp')
                    try:
                        temporary.write_text(json.dumps(items))
                        temporary.replace(cache_file)
                        for old in sorted(self.directory.glob('catalogue-*.json'), key=lambda p: p.stat().st_mtime, reverse=True)[12:]:
                            old.unlink(missing_ok=True)
                    except OSError:
                        pass
                    finally:
                        temporary.unlink(missing_ok=True)
                with self.lock:
                    if epoch == self.epoch:
                        self.metadata[key] = (time.monotonic() + (21600 if action == 'recommend' else 120), items)
                        self.metadata.move_to_end(key)
                        while len(self.metadata) > 12:
                            self.metadata.popitem(last=False)
            return {'items': [self._public(row) for row in items]}
        return self._new('metadata', work)

    def status(self, identity):
        with self.lock:
            job = self.jobs.get(identity)
            if not job:
                raise ValueError('This request expired. Try again.')
            value = {key: job[key] for key in ('status', 'items', 'error', 'progress')}
            if job['status'] == 'failed' and 'youtube_id' in job and identity == self.latest_prepare:
                value['openYouTube'] = True
                if job.get('mode') == 'video' and (self._cached(job['youtube_id'], 'audio') or self._cached(job['youtube_id'], 'wav')):
                    value['cachedAudio'] = True
            if job['status'] == 'ready' and job['kind'] == 'wav':
                value['savedFile'] = job['savedFile']
            if 'item' in job:
                value['item'] = self._public(job['item'])
            return value

    def wait_status(self, identity):
        """One bounded wait wakes immediately on completion or cancellation."""
        with self.lock:
            job = self.jobs.get(identity)
            if not job:
                raise ValueError('This request expired. Try again.')
            done = job['done']
        done.wait(.3)
        return self.status(identity)

    def cancel(self, identity):
        with self.lock:
            job = self.jobs.get(identity)
            if not job:
                return
            job['cancel'].set()
            job['done'].set()
            job.update(status='cancelled', error='Request cancelled.')
            # The search pipe checks cancellation during its bounded read.
            # Closing it gracefully lets the frozen bootloader clean up.
            process = None if job.get('catalogue') else job['process']
            job['future'].cancel()
        self._stop_process(process)

    def _load_playback_order(self):
        # Only hashed basenames are stored, most recently used first.
        try:
            if S_ISREG(self.playback_order_path.lstat().st_mode):
                with self.playback_order_path.open('rb') as stream:
                    order = stream.read(65 * MAX_PLAYBACK_FILES + 1).splitlines()
                if len(order) <= MAX_PLAYBACK_FILES and all(re.fullmatch(rb'[a-f0-9]{64}', key) for key in order):
                    return order
        except OSError:
            pass
        return []

    def _remember_playback_order(self, order):
        if order == self.playback_order:
            return
        self.playback_order = order
        temporary = self.playback_order_path.with_suffix('.' + secrets.token_hex(8) + '.tmp')
        try:
            with temporary.open('xb') as stream:
                stream.write(b'\n'.join(order))
            temporary.replace(self.playback_order_path)
        except OSError:
            # A read-only cache must not block playback.
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    def _prune(self, recent=None):
        # On Mac, mtime is part of the recording identity for separation,
        # analysis and saved practice. Never touch the media just to mark a
        # replay. The index only ranks files found here, never supplies paths.
        ranks = {key: i for i, key in enumerate(reversed(self.playback_order), 1)}
        files, keys = {}, {}
        for path in self.cache_directory.iterdir():
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if S_ISREG(info.st_mode):
                files[path] = info
                if self.verify_playback:
                    keys[path] = hashlib.sha256(os.fsencode(path.name)).hexdigest().encode('ascii')
        def priority(path):
            return path == recent, ranks.get(keys.get(path), 0), files[path].st_mtime_ns
        pinned = self.pinned if self.pinned in files else None
        total, count = (files[pinned].st_size, 1) if pinned else (0, 0)
        kept = []
        for path in sorted(files, key=priority, reverse=True):
            if path != pinned:
                size = files[path].st_size
                if total + size > MAX_CACHE or count >= MAX_PLAYBACK_FILES:
                    path.unlink(missing_ok=True)
                    continue
                total += size
                count += 1
            if self.verify_playback:
                kept.append(keys[path])
        if self.verify_playback:
            self._remember_playback_order(kept)

    def _playback_path(self, video, mode):
        suffix = {'video': '-video.mp4', 'audio': '-audio.m4a', 'wav': '-source.wav'}[mode]
        return self.cache_directory / (('verified-v1-' if self.verify_playback else '') + video + suffix)

    def _cached(self, video, mode):
        path = self._playback_path(video, mode)
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        return path if S_ISREG(info.st_mode) and 0 < info.st_size <= MAX_MEDIA else None

    def prepare(self, body):
        item = self._issued(body.get('item'), True)
        mode = body.get('mode', 'video' if item['kind'] == 'video' else 'audio')
        if mode not in ('audio', 'video'):
            raise ValueError('Choose audio or video playback.')
        if item['durationMs'] > 7200000:
            raise ValueError('Choose a recording shorter than two hours for playback.')
        suffix = '.mp4' if mode == 'video' else '.m4a'
        destination = self._playback_path(item['id'], mode)

        def work(job):
            with self.lock:
                self._check(job)
                cached = self._cached(item['id'], mode)
                # Practice already accepts a video source. Keep its identity and
                # existing analysis instead of requesting a second audio copy.
                if not cached and self.verify_playback and mode == 'audio':
                    cached = self._cached(item['id'], 'video') or self._cached(item['id'], 'wav')
                if cached:
                    if not self.verify_playback:
                        cached.touch()
                    self._prune(cached if self.verify_playback else None)
                    return {'path': cached, 'item': item, 'progress': 'Ready to play.'}
            workspace = Path(tempfile.mkdtemp(prefix='prepare-', dir=self.cache_directory))
            try:
                if self.download_directory and mode == 'audio':
                    from .mac_youtube_wav import restore_saved_wav
                    restored = restore_saved_wav(self, job, item['id'], workspace)
                    if restored:
                        return {'path': restored, 'item': item, 'progress': 'Ready to play.'}
                # AVC/AAC is shared by WebView2, WKWebView and supported GTK media
                # backends. Do not promise that arbitrary codecs can play in HTML.
                formats = ('bestvideo[height<=720][vcodec^=avc1]+bestaudio[acodec^=mp4a]/'
                           'best[height<=720][vcodec^=avc1][acodec^=mp4a]' if mode == 'video'
                           else 'bestaudio[ext=m4a]/best[ext=mp4][acodec^=mp4a]')
                if self.verify_playback and mode == 'audio':
                    # If AAC is absent, the bundled FFmpeg can still produce
                    # an M4A from a public Opus or muxed stream.
                    formats += '/bestaudio/best'
                arguments = ['--format', formats, '--max-filesize', str(MAX_MEDIA), '--ffmpeg-location', str(self.ffmpeg),
                             '--output', str(workspace / ('selected.%(ext)s')), '--no-part',
                             '--no-write-info-json', '--no-write-thumbnail', '--no-write-subs', '--no-write-auto-subs']
                if mode == 'video':
                    arguments += ['--merge-output-format', 'mp4', '--remux-video', 'mp4']
                else:
                    arguments += ['--extract-audio', '--audio-format', 'm4a']
                if self.verify_playback:
                    arguments += ['--no-simulate', '--print', 'after_move:%(id)s']
                arguments += ['--', item['url']]
                try:
                    receipt = self._command(job, arguments, seconds=120, workspace=workspace, output_limit=65536)
                except ProviderError:
                    self._check(job)
                    if self.verify_playback:
                        with self.lock:
                            job.update(youtube_id=item['id'], mode=mode)
                    raise
                self._check(job)
                if self.verify_playback and receipt.decode('utf-8', errors='strict').splitlines() != [item['id']]:
                    raise ValueError('The downloaded recording does not match the selected YouTube result.')
                source = workspace / ('selected' + suffix)
                if not source.is_file() or not 0 < source.stat().st_size <= MAX_MEDIA:
                    raise ValueError('No playable recording.')
                with self.lock:
                    source.replace(destination)
                    self._prune(destination if self.verify_playback else None)
                return {'path': destination, 'item': item, 'progress': 'Ready to play.'}
            finally:
                shutil.rmtree(workspace, ignore_errors=True)
        return self._new('prepare', work)

    def denied_video(self, identity):
        """Only the last failed playback can open, using the server-issued ID."""
        with self.lock:
            job = self.jobs.get(identity)
            if (not self.verify_playback or sys.platform != 'darwin' or self.closed
                    or identity != self.latest_prepare or not job or job['status'] != 'failed'
                    or not _VIDEO.fullmatch(job.get('youtube_id', ''))):
                raise ValueError('Select the recording again.')
            return job['youtube_id']

    def open_youtube(self, identity):
        video = self.denied_video(identity)
        try:
            subprocess.run(['/usr/bin/open', 'https://www.youtube.com/watch?v=' + video],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, check=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            raise ValueError('Could not open YouTube in your browser.') from None

    def select(self, identity):
        with self.lock:
            job = self.jobs.get(identity)
            if not job or job['kind'] != 'prepare' or job['status'] != 'ready':
                raise ValueError('Wait until playback is ready.')
            if self.verify_playback and identity != self.latest_prepare:
                raise ValueError('A newer recording was selected. Choose this result again to play it.')
            path = job['path']
            if not path.is_file() or not path.resolve().is_relative_to(self.cache_directory.resolve()):
                raise ValueError('The playback copy expired. Select the recording again.')
            self.pinned = path
            return path, self._public(job['item'])

    def history(self):
        with self.lock:
            return [self._public(row) for row in self.profile]

    def listened(self, body):
        item = self._issued(body.get('item'), True)
        seconds = body.get('seconds')
        if type(seconds) not in (int, float) or not math.isfinite(seconds) or not 10 <= seconds <= 7200:
            raise ValueError('Only active listening is counted.')
        with self.lock:
            if body['item'].get('profileEpoch') != self.profile_epoch:
                raise ValueError('Listening history was reset. Select the recording again.')
            previous = next((row for row in self.profile if row['id'] == item['id']), None)
            item['plays'] = min(1000, (previous.get('plays', 0) if previous else 0) + 1)
            self.profile = [item] + [row for row in self.profile if row['id'] != item['id']][:29]
            temporary = self.profile_path.with_suffix('.tmp')
            temporary.write_text(json.dumps(self.profile), encoding='utf-8')
            temporary.replace(self.profile_path)
            self.epoch += 1
            self.metadata.clear()

    def reset(self):
        with self.lock:
            self.profile = []
            self.epoch += 1
            self.profile_epoch += 1
            self.metadata.clear()
            self.profile_path.unlink(missing_ok=True)
            for cached in self.directory.glob('catalogue-*.json'):
                cached.unlink(missing_ok=True)

    def image(self, identity):
        if not self.verify_playback:
            return self._load_image(identity)
        with self.lock:
            if self.closed:
                raise ValueError('Blaze is closing.')
            if identity in self.pictures:
                self.pictures.move_to_end(identity)
                return self.pictures[identity]
            if identity not in self.images:
                raise ValueError('Image expired.')
            pending = self.image_requests.get(identity)
            leader = pending is None
            if leader:
                pending = Future()
                self.image_requests[identity] = pending
        if not leader:
            # Wait outside the catalogue lock; metadata and other images remain usable.
            return pending.result(timeout=40)
        try:
            result = self._load_image(identity)
            pending.set_result(result)
            return result
        except BaseException as error:
            pending.set_exception(error)
            raise
        finally:
            with self.lock:
                self.image_requests.pop(identity, None)

    def _remember_picture(self, identity, picture):
        with self.lock:
            self.pictures[identity] = picture
            self.pictures.move_to_end(identity)
            while len(self.pictures) > 32:
                self.pictures.popitem(last=False)
        return picture

    def _https_context(self):
        with self.https_context_lock:
            if self.https_context is None:
                environment = self._tls_environment({'cancel': threading.Event()}) if self.verify_playback else None
                context = ssl.create_default_context(cafile=environment['SSL_CERT_FILE']) if environment else ssl.create_default_context()
                if sys.platform == 'darwin' and not os.environ.get('SSL_CERT_FILE') and not environment:
                    # Match the packaged downloader: frozen OpenSSL CA paths
                    # can point at the build machine rather than this Mac.
                    roots = subprocess.run(['/usr/bin/security', 'find-certificate', '-a', '-p',
                        '/System/Library/Keychains/SystemRootCertificates.keychain'],
                        check=True, capture_output=True, timeout=15)
                    context.load_verify_locations(cadata=roots.stdout.decode('ascii'))
                self.https_context = context
            return self.https_context

    def _load_image(self, identity):
        with self.lock:
            if identity in self.pictures:
                self.pictures.move_to_end(identity)
                return self.pictures[identity]
            url = self.images.get(identity)
            fallback = self.image_fallbacks.get(identity)
        if not url:
            raise ValueError('Image expired.')
        stored = self.art_directory / (hashlib.sha256(url.encode()).hexdigest() + '.image')
        try:
            if not stored.is_symlink() and time.time() - stored.stat().st_mtime < 604800:
                with stored.open('rb') as stream:
                    cached = stream.read(1024 * 1024 + 64)
                header, data = cached.split(b'\n', 1)
                kind = header.decode('ascii')
                if kind in ('image/jpeg', 'image/png', 'image/webp') and 0 < len(data) <= 1024 * 1024:
                    return self._remember_picture(identity, (data, kind))
        except (OSError, ValueError, UnicodeError):
            pass
        request = Request(url, headers={'User-Agent': 'Blaze/1.0', 'Accept': 'image/jpeg,image/png,image/webp'})
        opener = build_opener(HTTPSHandler(context=self._https_context()), ImageRedirects())
        try:
            response = opener.open(request, timeout=8)
        except HTTPError as error:
            if error.code not in (403, 404) or not fallback or fallback == url:
                raise
            error.close()
            response = opener.open(Request(fallback, headers={'User-Agent': 'Blaze/1.0'}), timeout=8)
        with response as image_response:
            kind = image_response.headers.get_content_type()
            if kind not in ('image/jpeg', 'image/png', 'image/webp'):
                raise ValueError('Unsupported image.')
            data = image_response.read(1024 * 1024 + 1)
        if not data or len(data) > 1024 * 1024:
            raise ValueError('Image too large.')
        temporary = stored.with_suffix('.' + secrets.token_hex(8) + '.tmp')
        try:
            temporary.write_bytes(kind.encode('ascii') + b'\n' + data)
            temporary.replace(stored)
            for old in sorted(self.art_directory.glob('*.image'), key=lambda p: p.stat().st_mtime, reverse=True)[64:]:
                old.unlink(missing_ok=True)
        except OSError:
            pass
        finally:
            temporary.unlink(missing_ok=True)
        return self._remember_picture(identity, (data, kind))

    def close(self):
        with self.lock:
            self.closed = True
            identities = list(self.jobs)
        for identity in identities:
            self.cancel(identity)
        if self.catalogue:
            self.catalogue.close()
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.player_pool.shutdown(wait=False, cancel_futures=True)
        if self.tls_lock.acquire(blocking=False):
            try:
                if self.tls_folder is not None:
                    self.tls_folder.cleanup()
                    self.tls_folder = self.tls_file = None
            finally:
                self.tls_lock.release()
