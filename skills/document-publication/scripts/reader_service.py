"""Loopback-only service for generated publication pages."""
from contextlib import contextmanager
import functools
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import sys
import threading
import traceback
from urllib.parse import unquote, urlsplit

from publication import DEFAULT_STATE, PublicationRefresh, read_registry
from reader_presentation import FEEDBACK_ORIGIN

CLIENT_DISCONNECTS = (BrokenPipeError, ConnectionResetError)


@contextmanager
def failure_logging(state):
    logger = logging.Logger('research-reader')
    handler = RotatingFileHandler(state / 'reader-failures.log', maxBytes=256 * 1024,
                                  backupCount=1, delay=True, encoding='utf-8')
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(name)s %(message)s'))
    logger.addHandler(handler)
    try:
        yield logger
    finally:
        handler.close()


def record_failure(logger, operation, error):
    # Request targets and exception text can contain URLs with credentials.
    frames = traceback.extract_tb(error.__traceback__, limit=-8)
    location = ' '.join(f'{Path(frame.filename).name}:{frame.lineno}:{frame.name}' for frame in frames)
    logger.error('operation=%s status=%s errno=%s location=%s',
                 operation, type(error).__name__, getattr(error, 'errno', None), location)


class ReaderHandler(SimpleHTTPRequestHandler):
    def handle(self):
        try:
            super().handle()
        except CLIENT_DISCONNECTS:
            self.close_connection = True

    def accepted_host(self):
        """Refuse a page on another site whose name was pointed at this machine to read the publications."""
        port = self.server.server_port
        return self.headers.get('Host') in {f'127.0.0.1:{port}', f'localhost:{port}', self.server.public_host}

    def do_GET(self):
        if not self.accepted_host():
            self.send_error(403)
            return
        path = unquote(urlsplit(self.path).path)
        if path == '/reader' or path.startswith('/reader/'):
            path = path[len('/reader'):] or '/'
        if ('\\' in path or any(part.startswith('.') for part in path.split('/'))
                or not (path.endswith('/') or path.endswith('.html'))):
            self.send_error(404)
            return
        candidate = Path(self.directory) / path.lstrip('/')
        if not candidate.resolve().is_relative_to(Path(self.directory).resolve()):
            self.send_error(404)
            return
        self.path = path
        super().do_GET()

    def do_HEAD(self):
        self.send_error(405)

    def list_directory(self, path):
        self.send_error(404)
        return None

    def end_headers(self):
        self.send_header('Cache-Control', 'no-cache')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', f"default-src 'none'; script-src {FEEDBACK_ORIGIN}; style-src 'unsafe-inline' {FEEDBACK_ORIGIN}; img-src https: data:; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        super().end_headers()

    def log_message(self, format, *args):
        pass

    def log_request(self, code='-', size='-'):
        logger = getattr(self.server, 'failure_log', None)
        if logger is not None and isinstance(code, int) and code >= 400:
            logger.warning('operation=request status=%d', code)


class ReaderServer(ThreadingHTTPServer):
    def __init__(self, address, state, failure_log):
        self.failure_log = failure_log
        self.public_host = urlsplit(read_registry(state)['origin']).netloc
        super().__init__(address, functools.partial(ReaderHandler, directory=str(state / 'site')))

    def handle_error(self, request, client_address):
        error = sys.exc_info()[1]
        if not isinstance(error, CLIENT_DISCONNECTS):
            record_failure(self.failure_log, 'request', error)


def refresh_publications(publications, interval, stopped, logger):
    while not stopped.wait(interval):
        try:
            publications.refresh()
        except Exception as error:
            record_failure(logger, 'refresh', error)


def main(state=DEFAULT_STATE):
    state = Path(state)
    with failure_logging(state) as logger:
        try:
            publications = PublicationRefresh(state)
            publications.refresh()
            interval = read_registry(state).get('refresh_seconds', 30)
            stopped = threading.Event()

            with ReaderServer(('127.0.0.1', 8767), state, logger) as server:
                worker = threading.Thread(target=refresh_publications, name='document-refresh',
                                          args=(publications, interval, stopped, logger), daemon=True)
                worker.start()
                try:
                    print('Research reader listening on 127.0.0.1:8767', flush=True)
                    server.serve_forever()
                finally:
                    stopped.set()
                    worker.join()
        except Exception as error:
            record_failure(logger, 'service', error)
            raise SystemExit(1) from None


if __name__ == '__main__':
    main()
