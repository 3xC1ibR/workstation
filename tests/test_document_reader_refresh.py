import contextlib
import errno
import io
from pathlib import Path
import socket
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

SCRIPTS = Path(__file__).resolve().parents[1] / 'skills/document-publication/scripts'
sys.path.insert(0, str(SCRIPTS))

import publication
from reader_service import ReaderHandler, ReaderServer, failure_logging, refresh_publications


def state_metadata(state):
    metadata = {}
    for path in (state, *state.rglob('*')):
        info = path.lstat()
        metadata[path.relative_to(state)] = (info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size)
    return metadata


class PublicationRefreshTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state = self.root / 'state'
        self.registry = self.state / 'registry.json'
        publication.save_json(self.registry, {'version': 1, 'origin': 'https://reader.example',
                                               'refresh_seconds': 30, 'documents': []})
        self.source = self.root / 'report.md'
        self.source.write_text('# Report\n\nFirst revision.\n')
        self.entry = publication.register(self.state, self.source, 'live')
        self.site = self.state / 'site'
        self.output = self.site / self.entry['path']
        self.refresh = publication.PublicationRefresh(self.state)
        self.assertTrue(self.refresh.refresh())

    def test_idle_refresh_leaves_all_files_and_directories_untouched(self):
        before = state_metadata(self.state)
        with patch.object(publication, 'read_registry', side_effect=AssertionError('Registry read')), \
                patch.object(publication, 'generate_locked', side_effect=AssertionError('Render')), \
                patch.object(publication.os, 'fchmod', side_effect=AssertionError('Lock metadata write')):
            self.assertFalse(self.refresh.refresh())
            self.assertFalse(self.refresh.refresh())
        self.assertEqual(state_metadata(self.state), before)

    def test_source_edit_renders_on_next_refresh_and_preserves_unchanged_outputs(self):
        before = state_metadata(self.state)
        self.source.write_text('# Report\n\nLater revision.\n')
        self.assertTrue(self.refresh.refresh())
        self.assertIn('Later revision.', self.output.read_text())
        after = state_metadata(self.state)
        output = self.output.relative_to(self.state)
        self.assertNotEqual(after[output][0], before[output][0])
        for path in ('manifest.json', 'site/index.html', 'site/documents/index.html', '.publication.lock'):
            with self.subTest(path=path):
                self.assertEqual(after[Path(path)], before[Path(path)])
        self.assertFalse(self.refresh.refresh())
        self.assertEqual(state_metadata(self.state), after)

    def test_unchanged_bytes_keep_the_same_inode_during_regeneration(self):
        unchanged = self.source.read_bytes()
        replacement = self.source.with_suffix('.replacement')
        replacement.write_bytes(unchanged)
        replacement.replace(self.source)
        before = state_metadata(self.state)
        with patch.object(publication.os, 'replace', side_effect=AssertionError('Unexpected write')):
            self.assertTrue(self.refresh.refresh())
        self.assertEqual(state_metadata(self.state), before)

    def test_registry_change_updates_existing_document_and_index(self):
        registry = publication.read_registry(self.state)
        registry['documents'][0]['title'] = 'Revised title'
        publication.save_json(self.registry, registry)
        self.assertTrue(self.refresh.refresh())
        self.assertIn('<title>Revised title', self.output.read_text())
        self.assertIn('Revised title', (self.site / 'index.html').read_text())
        self.assertFalse(self.refresh.refresh())

    def test_publish_and_withdraw_reconcile_with_running_refresh(self):
        source = self.root / 'neighbor.md'
        source.write_text('# Neighbor\n\nSnapshot content.\n')
        entry = publication.register(self.state, source)
        output = self.site / entry['path']
        before = state_metadata(self.state)
        self.assertTrue(self.refresh.refresh())
        self.assertEqual(state_metadata(self.state), before)
        source.write_text('# Changed original\n')
        self.assertFalse(self.refresh.refresh())
        self.assertIn('Snapshot content.', output.read_text())
        publication.remove(self.state, entry['id'])
        self.assertTrue(self.refresh.refresh())
        self.assertFalse(output.exists())
        self.assertNotIn('Neighbor', (self.site / 'index.html').read_text())

    def test_live_source_removal_and_return_update_stale_notice(self):
        self.source.unlink()
        self.assertTrue(self.refresh.refresh())
        self.assertIn('First revision.', self.output.read_text())
        self.assertIn('Source unavailable', self.output.read_text())
        self.assertFalse(self.refresh.refresh())
        self.source.write_text('# Restored report\n')
        self.assertTrue(self.refresh.refresh())
        self.assertIn('Restored report', self.output.read_text())
        self.assertNotIn('Source unavailable', self.output.read_text())

    def test_deleted_output_and_rendered_state_are_restored(self):
        self.output.unlink()
        (self.state / 'rendered.json').unlink()
        self.assertTrue(self.refresh.refresh())
        self.assertIn('First revision.', self.output.read_text())
        self.assertTrue((self.state / 'rendered.json').is_file())
        self.assertFalse(self.refresh.refresh())

    def test_edit_during_render_is_observed_on_next_refresh(self):
        self.source.write_text('# Interim report\n')
        read_source = publication.read_source

        def read_and_edit(path):
            result = read_source(path)
            path.write_text('# Latest report\n')
            return result

        with patch.object(publication, 'read_source', side_effect=read_and_edit):
            self.assertTrue(self.refresh.refresh())
        self.assertIn('Interim report', self.output.read_text())
        self.assertTrue(self.refresh.refresh())
        self.assertIn('Latest report', self.output.read_text())

    def test_periodic_refresh_logs_failure_and_retries_at_next_interval(self):
        self.source.write_text('# Revised report\n')
        stopped = Mock()
        stopped.wait.side_effect = [False, False, True]
        write = publication.atomic_write
        failures = [OSError(errno.ENOSPC, 'Temporary write failure')]

        def write_after_failure(path, content):
            if path == self.output and failures:
                raise failures.pop()
            return write(path, content)

        with failure_logging(self.state) as logger, \
                patch.object(publication, 'atomic_write', side_effect=write_after_failure):
            refresh_publications(self.refresh, 30, stopped, logger)

        self.assertEqual(stopped.wait.call_args_list, [call(30)] * 3)
        self.assertIn('Revised report', self.output.read_text())
        log = (self.state / 'reader-failures.log').read_text()
        self.assertIn(f'operation=refresh status=OSError errno={errno.ENOSPC}', log)
        self.assertFalse(self.refresh.refresh())


class ReaderFailureTests(unittest.TestCase):
    def test_disconnected_get_closes_cleanly_without_logging(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            (state / 'index.html').write_text('<h1>Report</h1>')
            for exception in (BrokenPipeError, ConnectionResetError):
                with self.subTest(exception=exception), failure_logging(state) as logger:
                    server = SimpleNamespace(failure_log=logger)
                    error_output = io.StringIO()
                    client, connection = socket.socketpair()
                    with client, connection:
                        client.sendall(b'GET / HTTP/1.0\r\n\r\n')
                        client.shutdown(socket.SHUT_WR)
                        with patch.object(ReaderHandler, 'copyfile', side_effect=exception) as copy, \
                                contextlib.redirect_stderr(error_output):
                            handler = ReaderHandler(connection, ('127.0.0.1', 0), server, directory=state)
                        copy.assert_called_once()
                        self.assertTrue(handler.close_connection)
                    self.assertEqual(error_output.getvalue(), '')
                    self.assertFalse((state / 'reader-failures.log').exists())

    def test_unexpected_server_failures_are_durable_bounded_and_exclude_request_data(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            with failure_logging(state) as logger, ReaderServer(('127.0.0.1', 0), state, logger) as server:
                size_limit = 512
                logger.handlers[0].maxBytes = size_limit
                for _ in range(12):
                    try:
                        raise RuntimeError('private request data')
                    except RuntimeError:
                        server.handle_error(None, ('127.0.0.1', 0))
            logs = sorted(state.glob('reader-failures.log*'))
            self.assertEqual(len(logs), 2)
            for log in logs:
                self.assertLessEqual(log.stat().st_size, size_limit)
                content = log.read_text()
                self.assertIn('operation=request status=RuntimeError', content)
                self.assertNotIn('private request data', content)
