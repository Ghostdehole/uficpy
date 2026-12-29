"""Exercise the official core updater without network or repository writes."""
import base64
import hashlib
import importlib.util
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
import zipfile

SCRIPT = pathlib.Path(__file__).resolve().parents[1]/'scripts/sync_core.py'
spec = importlib.util.spec_from_file_location('sync_core', SCRIPT)
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)
RELEASES = 'https://github.com/Genymobile/scrcpy/releases'


def jar(payload, member='classes.dex'):
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        archive.writestr(member, payload)
    return data.getvalue()


def digest(data):
    return hashlib.sha256(data).hexdigest()


class CoreSyncTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.output = self.root/'outputs'
        self.summary = self.root/'summary'
        env = patch.dict(os.environ, {'GITHUB_EVENT_NAME': '', 'GITHUB_OUTPUT': str(self.output),
                                      'GITHUB_STEP_SUMMARY': str(self.summary)})
        env.start()
        self.addCleanup(env.stop)
        (self.root/'scripts').mkdir()
        self.sources = {name: name.encode() for name in sync.SOURCES}
        self.previous = {**self.sources, 'DesktopConnection.java': b'old connection',
                         'Options.java': b'old options'}
        contract = {'reviewed_version': '5.1',
                    'source_sha256': {k: digest(v) for k, v in self.sources.items()},
                    'previous_versions': {'5.0.1': {k: digest(v) for k, v in self.previous.items()}}}
        (self.root/'scripts/core-contract.json').write_text(json.dumps(contract))
        self.old = jar(b'old')
        lock = {'version': '5.1', 'sha256': digest(self.old), 'source': RELEASES+'/tag/v5.1'}
        (self.root/'core-lock.json').write_text(json.dumps(lock))
        (self.root/'version.txt').write_text('5.1\n')
        (self.root/'scrcpy-server.jar').write_bytes(self.old)
        self.new = jar(b'new')

    def update(self, request='latest', tag='v5.1.1', checksum=None):
        name = 'scrcpy-server-'+tag
        asset = {'name': name, 'browser_download_url': f'{RELEASES}/download/{tag}/{name}',
                 'digest': 'sha256:'+(checksum or digest(self.new))}
        release = {'tag_name': tag, 'html_url': RELEASES+'/tag/'+tag, 'assets': [asset]}

        def fetch(url):
            if url.startswith(sync.API):
                return json.dumps(release).encode()
            if url == asset['browser_download_url']:
                return self.new
            return self.sources[url.rsplit('/', 1)[-1]]

        with patch.object(sync, 'ROOT', self.root), patch.object(sync, 'fetch', fetch), \
                patch.object(sys, 'argv', ['sync_core.py', '--version', request]):
            sync.main()

    def test_compatible_latest_updates_jar_and_identity_together(self):
        self.update()
        self.assertEqual((self.root/'scrcpy-server.jar').read_bytes(), self.new)
        self.assertEqual((self.root/'version.txt').read_text().strip(), '5.1.1')
        self.assertEqual(json.loads((self.root/'core-lock.json').read_text()),
                         {'version': '5.1.1', 'sha256': digest(self.new), 'source': RELEASES+'/tag/v5.1.1'})

    def core_files(self):
        files = [self.root/name for name in ('scrcpy-server.jar', 'version.txt', 'core-lock.json')]
        return [p.read_bytes() for p in files]

    def reject(self, **options):
        before = self.core_files()
        with self.assertRaises((RuntimeError, ValueError, zipfile.BadZipFile)):
            self.update(**options)
        self.assertEqual(self.core_files(), before)
        self.assertFalse(self.output.exists())

    def test_source_change_requires_review(self):
        self.sources['Options.java'] += b'changed'
        for event in ('', 'pull_request', 'push', 'workflow_dispatch'):
            with self.subTest(event=event), patch.dict(os.environ, GITHUB_EVENT_NAME=event):
                self.reject()

    @patch.dict(os.environ, GITHUB_EVENT_NAME='schedule')
    def test_schedule_defers_unreviewed_upgrade_without_releasing_or_changing_files(self):
        before = self.core_files()
        self.sources['Options.java'] += b'changed'
        # Keep the simulated warning out of the CI runner's annotations.
        with patch('sys.stdout', new_callable=io.StringIO) as log:
            self.update(tag='v5.10')
        self.assertIn('::warning::scrcpy v5.10', log.getvalue())
        self.assertEqual(self.core_files(), before)
        self.assertFalse(self.output.exists())
        self.assertIn('v5.10', self.summary.read_text())
        self.assertIn('Options.java', self.summary.read_text())

    @patch.dict(os.environ, GITHUB_EVENT_NAME='schedule')
    def test_schedule_never_defers_changed_known_sources_or_integrity_failures(self):
        self.sources['Options.java'] += b'changed'
        self.reject(tag='v5.0.1')
        self.reject(request='5.2', tag='v5.2')
        self.reject(checksum='0'*64)
        self.new = jar(b'not a server', 'README')
        self.reject()
        self.new = self.old
        self.reject(tag='v5.1')
        self.assertFalse(self.summary.exists())

    @patch.dict(os.environ, GITHUB_EVENT_NAME='schedule')
    def test_schedule_allows_verified_compatible_update(self):
        self.update()
        self.assertEqual(self.output.read_text(), 'verified=true\n')
        self.assertEqual((self.root/'scrcpy-server.jar').read_bytes(), self.new)

    def test_previous_contract_is_complete_and_tag_specific(self):
        self.sources['Options.java'] = self.previous['Options.java']
        self.reject(request='5.0.1', tag='v5.0.1')  # Mixed old options and new connection.
        self.sources = self.previous
        self.reject()  # A future version cannot reuse this older contract.
        self.reject(tag='v5.0.1')  # Only an explicit request may use an older review.
        self.update(request='5.0.1', tag='v5.0.1')
        self.assertEqual((self.root/'version.txt').read_text().strip(), '5.0.1')

    def test_explicit_version_must_match_the_returned_tag(self):
        self.reject(request='5.1.2', tag='v5.1.1')

    def test_download_must_match_official_digest(self):
        self.reject(checksum='0'*64)

    def test_locked_rejects_new_bytes_even_with_matching_official_digest(self):
        self.reject(request='locked', tag='v5.1')

    def test_locked_accepts_original_bytes(self):
        self.new = self.old
        self.update(request='locked', tag='v5.1')
        self.assertEqual((self.root/'scrcpy-server.jar').read_bytes(), self.old)

    def test_valid_digest_cannot_substitute_for_an_android_server(self):
        self.new = jar(b'not a server', 'README')
        self.reject()


class DownloadTests(unittest.TestCase):
    @patch('time.sleep')
    @patch('urllib.request.urlopen')
    def test_persistent_raw_503_uses_official_api_at_same_tag(self, open_url, _sleep):
        path = 'server/src/main/java/com/genymobile/scrcpy/device/DesktopConnection.java'
        source = b'// source\n' * 20
        item = {'type': 'file', 'path': path, 'encoding': 'base64',
                'content': base64.encodebytes(source).decode()}
        busy = HTTPError('raw', 503, 'busy', {}, None)
        open_url.side_effect = [busy] * 3 + [io.BytesIO(json.dumps(item).encode())]
        self.assertEqual(sync.fetch_source('v5.2', 'device/DesktopConnection.java'), source)
        self.assertEqual(open_url.call_args.args[0].full_url,
                         f'https://api.github.com/repos/Genymobile/scrcpy/contents/{path}?ref=v5.2')

    @patch('urllib.request.urlopen')
    def test_missing_source_is_not_retried_via_another_endpoint(self, open_url):
        open_url.side_effect = HTTPError('raw', 404, 'missing', {}, None)
        with self.assertRaises(HTTPError):
            sync.fetch_source('v5.2', 'Options.java')
        self.assertEqual(open_url.call_count, 1)

    @patch('time.sleep')
    @patch('urllib.request.urlopen')
    def test_temporary_server_error_recovers(self, open_url, _sleep):
        open_url.side_effect = [HTTPError(sync.API, 503, 'busy', {}, None), io.BytesIO(b'ok')]
        self.assertEqual(sync.fetch(sync.API), b'ok')

    @patch('time.sleep')
    @patch('urllib.request.urlopen')
    def test_retries_are_limited_to_transient_failures(self, open_url, _sleep):
        for status, attempts in [(503, 3), (404, 1)]:
            with self.subTest(status=status):
                open_url.reset_mock()
                open_url.side_effect = HTTPError(sync.API, status, 'unavailable', {}, None)
                with self.assertRaises(HTTPError):
                    sync.fetch(sync.API)
                self.assertEqual(open_url.call_count, attempts)
