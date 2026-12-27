"""One idle search helper for the packaged Mac app. No listening socket."""
import json
import os
import selectors
import subprocess
import threading
import time


class Catalogue:
    def __init__(self):
        self.lock = threading.Lock()
        self.idle = self.timer = None
        self.closed = False
        self.supported = True

    @staticmethod
    def _dispose(process):
        process.stdin.close()
        process.stdout.close()
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    def _expire(self, process):
        with self.lock:
            if self.idle is not process or self.timer is not threading.current_thread():
                return
            self.idle = self.timer = None
        self._dispose(process)

    def close(self):
        with self.lock:
            self.closed = True
            if self.timer:
                self.timer.cancel()
            process = self.idle
            self.idle = self.timer = None
        if process:
            self._dispose(process)

    def query(self, owner, job, target, limit):
        from .discovery import SearchUnavailable, _provider_error

        with self.lock:
            if self.closed or not self.supported:
                return None
            process = self.idle
            if self.timer:
                self.timer.cancel()
            self.idle = self.timer = None
        if process and process.poll() is not None:
            self._dispose(process)
            process = None
        fresh = process is None
        if fresh:
            env = owner._tls_environment(job)
            owner._check(job)
            process = subprocess.Popen([str(owner._executable()), '--blaze-catalogue'],
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, env=env, bufsize=0,
                                       start_new_session=True)
        reusable = False
        sent = False
        try:
            with owner.lock:
                job['process'] = process
                job['catalogue'] = True
            deadline = min(job['deadline'], time.monotonic()+20)
            with selectors.DefaultSelector() as poll:
                poll.register(process.stdout, selectors.EVENT_READ)

                def read_line(bound):
                    data = bytearray()
                    while len(data) <= bound:
                        owner._check(job)
                        remaining = deadline-time.monotonic()
                        if remaining <= 0:
                            raise SearchUnavailable('YouTube took too long to respond. Try again.')
                        if not poll.select(min(remaining, .05)):
                            continue
                        block = os.read(process.stdout.fileno(), min(65536, bound+1-len(data)))
                        if not block:
                            raise EOFError
                        data.extend(block)
                        if data.endswith(b'\n') and len(data) <= bound:
                            return data
                    raise ValueError('Request returned too much data.')

                if fresh and read_line(64) != b'blaze-catalogue-1\n':
                    raise EOFError
                owner._check(job)
                message = json.dumps([target, limit]).encode() + b'\n'
                if process.stdin.write(message) != len(message):
                    raise EOFError
                sent = True
                reply = json.loads(read_line(1024**2+1))
                owner._check(job)
                reusable = True
                if 'error' in reply:
                    raise _provider_error(reply['error'].encode())
                return reply['page']
        except (EOFError, BrokenPipeError):
            owner._check(job)
            if not sent:
                # Support user-replaced CLI binaries without this private mode.
                if fresh:
                    self.supported = False
                return None
            raise SearchUnavailable('YouTube search stopped. Try again.') from None
        finally:
            with owner.lock:
                job['process'] = None
                job.pop('catalogue', None)
                reusable = reusable and not job['cancel'].is_set() and not owner.closed
            with self.lock:
                if reusable and not self.closed and self.idle is None:
                    self.idle = process
                    self.timer = threading.Timer(60, self._expire, args=(process,))
                    self.timer.daemon = True
                    self.timer.start()
                    process = None
            if process:
                self._dispose(process)
