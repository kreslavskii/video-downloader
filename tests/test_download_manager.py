from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from download_manager import DownloadManager, DownloadOptions, build_command, resolve_smotrim, validate_options


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass


def wait_until(predicate, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError('Превышено время ожидания')


class ManagerTests(unittest.TestCase):
    def setUp(self):
        scratch = Path(__file__).resolve().parents[1] / '_work'
        scratch.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='video-download-test-', dir=scratch)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.options = DownloadOptions(str(self.root / 'скачанные файлы'))
        self.manager = DownloadManager()
        self.addCleanup(self.manager.close)

    def test_rejects_invalid_inputs_before_starting(self):
        for urls in ([], ['file:///secret'], ['--exec=calc'], ['https://'],
                     ['https://example.org/a b'], ['https://example.org:99999/video']):
            with self.subTest(urls=urls), self.assertRaises(ValueError):
                self.manager.start(urls, self.options)
            self.assertFalse(self.manager.snapshot()['busy'])
        with self.assertRaises(ValueError):
            validate_options(['https://example.org'], DownloadOptions(''))

    def test_cookies_validation(self):
        cookies = self.root / 'cookies.txt'
        cookies.write_text('not cookies', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'Netscape'):
            validate_options(['https://example.org'], DownloadOptions(str(self.root), cookies=str(cookies)))
        cookies.write_text('# Netscape HTTP Cookie File\n', encoding='utf-8')
        options = validate_options(['https://example.org'], DownloadOptions(str(self.root), cookies=str(cookies)))
        self.assertEqual(options.cookies, str(cookies.resolve()))

    def test_missing_ffmpeg_requires_original_output_format(self):
        with patch('download_manager.shutil.which', return_value=None):
            with self.assertRaisesRegex(ValueError, 'ffmpeg'):
                validate_options(['https://example.org'], self.options)
            original = DownloadOptions(str(self.root), container='auto')
            validate_options(['https://example.org'], original)
            command = build_command('https://example.org', original)
            self.assertIn('b[vcodec!=none][acodec!=none]', command)
            for quality, container in [('720', 'auto'), ('audio', 'auto'), ('best', 'mp4')]:
                with self.assertRaisesRegex(ValueError, 'ffmpeg'):
                    validate_options(['https://example.org'], DownloadOptions(str(self.root), quality, container))

    def test_mp4_default_uses_converter_and_audio_stays_mp3(self):
        self.assertEqual(self.options.container, 'mp4')
        command = build_command('https://example.org', self.options)
        self.assertEqual(command[command.index('--recode-video') + 1], 'mp4')
        self.assertNotIn('--merge-output-format', command)
        self.assertNotIn('--remux-video', command)
        audio = build_command('https://example.org', DownloadOptions(str(self.root), quality='audio'))
        self.assertNotIn('--recode-video', audio)
        self.assertEqual(audio[audio.index('--audio-format') + 1], 'mp3')

    def test_smotrim_uses_current_script_filename(self):
        payload = {'data': {'streams': {'m3u8': 'https://example.org/stream.m3u8'},
                            'episode': {'title': 'Тест'}}}
        with patch('urllib.request.urlopen', return_value=StringIO(json.dumps(payload))):
            result = resolve_smotrim('https://smotrim.ru/video/123')
        self.assertEqual(result, ('Тест', 'https://example.org/stream.m3u8', 'Тест [123].%(ext)s'))

    def test_progress_does_not_finish_job(self):
        job = {'status': 'running'}
        self.manager._read_line(job, '__PROGRESS__' + json.dumps({
            'status': 'finished', 'downloaded_bytes': 100, 'total_bytes': 100, 'speed': 1024, 'eta': 0}))
        self.assertEqual(job['status'], 'running')
        self.assertEqual(job['progress'], 1)
        self.manager._read_line(job, '__POSTPROCESS__')
        self.assertIsNone(job['progress'])
        self.manager._read_line(job, '__PROGRESS__' + json.dumps({'downloaded_bytes': 100}))
        self.assertIsNone(job['progress'])

    def test_progress_template_handles_missing_optional_fields(self):
        from yt_dlp import YoutubeDL
        command = build_command('https://example.org', self.options)
        template = command[command.index('--progress-template') + 1].removeprefix('download:')
        rendered = YoutubeDL().evaluate_outtmpl(template, {'progress': {'status': 'downloading', 'downloaded_bytes': 42}})
        job = {'status': 'running'}
        self.manager._read_line(job, rendered)
        self.assertIsNone(job['progress'])
        self.assertEqual(job['status'], 'running')

    def test_success_requires_existing_final_file(self):
        script = "print('__FILE__' + __import__('json').dumps('missing-video.mp4'))"
        with patch('download_manager.build_command', return_value=[sys.executable, '-c', script]):
            self.manager.start(['https://example.org/video'], self.options)
            wait_until(lambda: not self.manager.snapshot()['busy'])
        self.assertEqual(self.manager.snapshot()['jobs'][0]['status'], 'error')

    def test_smotrim_cancel_before_process_creation(self):
        entered, release = threading.Event(), threading.Event()

        def resolve(_url):
            entered.set()
            release.wait(5)
            return ('Название', 'https://example.org/stream.m3u8', 'title.%(ext)s')

        with patch('download_manager.resolve_smotrim', side_effect=resolve), patch('download_manager.subprocess.Popen') as popen:
            self.manager.start(['https://smotrim.ru/video/123', 'https://example.org/next'], self.options)
            self.assertTrue(entered.wait(3))
            self.manager.cancel()
            with self.assertRaises(ValueError):
                self.manager.start(['https://example.org/new'], self.options)
            release.set()
            wait_until(lambda: not self.manager.snapshot()['busy'])
            popen.assert_not_called()
        self.assertEqual([job['status'] for job in self.manager.snapshot()['jobs']], ['cancelled', 'cancelled'])

    @unittest.skipUnless(os.name == 'nt', 'Проверка дерева процессов Windows')
    def test_cancel_terminates_child_and_pending_jobs(self):
        marker = self.root / 'child.pid'
        script = (
            'import subprocess, sys, pathlib, time; '
            'child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]); '
            f'pathlib.Path({str(marker)!r}).write_text(str(child.pid)); '
            'print("started", flush=True); time.sleep(60)'
        )
        with patch('download_manager.build_command', return_value=[sys.executable, '-u', '-c', script]):
            self.manager.start(['https://example.org/first', 'https://example.org/next'], self.options)
            wait_until(marker.exists)
            child_pid = int(marker.read_text())
            self.manager.cancel()
            wait_until(lambda: not self.manager.snapshot()['busy'])
        self.assertEqual([job['status'] for job in self.manager.snapshot()['jobs']], ['cancelled', 'cancelled'])
        result = subprocess.run(['tasklist', '/FI', f'PID eq {child_pid}', '/FO', 'CSV', '/NH'],
                                capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertNotIn(f'"{child_pid}"', result.stdout)

    @unittest.skipUnless(shutil.which('ffmpeg'), 'Для создания тестового видео нужен ffmpeg')
    def test_real_conversion_to_mp4_mkv_and_original_format(self):
        fixture = self.root / 'sample.webm'
        subprocess.run(['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error',
                        '-f', 'lavfi', '-i', 'color=c=blue:s=64x64:d=0.25',
                        '-f', 'lavfi', '-i', 'sine=frequency=440:duration=0.25',
                        '-c:v', 'libvpx-vp9', '-c:a', 'libopus', '-shortest', str(fixture)], check=True)
        server = ThreadingHTTPServer(('127.0.0.1', 0), partial(QuietHandler, directory=str(self.root)))
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f'http://127.0.0.1:{server.server_port}/sample.webm'
        for target, extension in [('mp4', '.mp4'), ('mkv', '.mkv'), ('auto', '.webm')]:
            with self.subTest(target=target):
                options = DownloadOptions(str(self.root / target), container=target)
                self.manager.start([url], options)
                wait_until(lambda: not self.manager.snapshot()['busy'], timeout=40)
                state = self.manager.snapshot()
                job = state['jobs'][0]
                self.assertEqual(job['status'], 'done', state['logs'])
                result = Path(job['filepath'])
                self.assertEqual(result.suffix, extension)
                probe = subprocess.run(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', str(result)],
                                       check=True, capture_output=True, text=True)
                streams = json.loads(probe.stdout)['streams']
                self.assertEqual({stream['codec_type'] for stream in streams}, {'video', 'audio'})
                if target == 'mp4':
                    self.assertEqual({stream['codec_name'] for stream in streams}, {'h264', 'aac'})
                if target == 'auto':
                    self.assertEqual(result.read_bytes(), fixture.read_bytes())

    @unittest.skipUnless(shutil.which('ffmpeg'), 'Для создания тестового видео нужен ffmpeg')
    def test_truncated_audio_is_not_reported_as_saved(self):
        complete = self.root / 'complete.m4a'
        subprocess.run(['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error',
                        '-f', 'lavfi', '-i', 'sine=frequency=440:duration=12',
                        '-c:a', 'aac', '-b:a', '128k', '-movflags', '+faststart', str(complete)], check=True)
        content = complete.read_bytes()
        (self.root / 'truncated.m4a').write_bytes(content[:len(content) // 2])
        server = ThreadingHTTPServer(('127.0.0.1', 0), partial(QuietHandler, directory=str(self.root)))
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f'http://127.0.0.1:{server.server_port}'
        info_path = self.root / 'audio.info.json'

        def command(url, options, template=None):
            return build_command(url, options, template)[:-2] + ['--load-info-json', str(info_path)]

        with patch('download_manager.build_command', side_effect=command), \
                patch.object(self.manager, '_download_with_browser') as browser:
            for source, expected_status in [('truncated', 'error'), ('complete', 'done')]:
                info_path.write_text(json.dumps(dict(id='audio', title='Audio', duration=12,
                                                    url=f'{base}/{source}.m4a', ext='m4a',
                                                    vcodec='none', acodec='aac')), encoding='utf-8')
                options = DownloadOptions(str(self.root / source), quality='audio', container='auto')
                self.manager.start([base + '/' + source + '.m4a'], options)
                wait_until(lambda: not self.manager.snapshot()['busy'], timeout=30)
                state = self.manager.snapshot()
                job = state['jobs'][0]
                self.assertEqual(job['status'], expected_status, state['logs'])
                self.assertEqual(job['expected_duration'], 12)
                result = Path(job['filepath'])
                self.assertEqual(result.suffix, '.mp3')
                self.assertTrue(result.is_file())
                if source == 'truncated':
                    self.assertIn('Файл неполный', job['detail'])
                    self.assertLess(job['actual_duration'], 10)
                    modified = result.stat().st_mtime_ns
                    # Existing shortened files must not become successful on retry.
                    self.manager.start([base + '/truncated.m4a'], options)
                    wait_until(lambda: not self.manager.snapshot()['busy'], timeout=30)
                    self.assertEqual(self.manager.snapshot()['jobs'][0]['status'], 'error')
                    self.assertEqual(result.stat().st_mtime_ns, modified)
                else:
                    self.assertAlmostEqual(job['actual_duration'], 12, delta=0.1)
            browser.assert_not_called()

    @unittest.skipUnless(shutil.which('ffmpeg'), 'Для создания тестового видео нужен ffmpeg')
    def test_real_download_error_then_success_and_existing_file(self):
        fixture = self.root / 'sample.mp4'
        subprocess.run(['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error',
                        '-f', 'lavfi', '-i', 'color=c=blue:s=64x64:d=0.25',
                        '-f', 'lavfi', '-i', 'sine=frequency=440:duration=0.25',
                        '-c:v', 'mpeg4', '-c:a', 'aac', '-shortest', str(fixture)], check=True)
        server = ThreadingHTTPServer(('127.0.0.1', 0), partial(QuietHandler, directory=str(self.root)))
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f'http://127.0.0.1:{server.server_port}'
        self.manager.start([base + '/missing.mp4', base + '/sample.mp4'], self.options)
        wait_until(lambda: not self.manager.snapshot()['busy'], timeout=40)
        state = self.manager.snapshot()
        self.assertEqual([job['status'] for job in state['jobs']], ['error', 'done'], state['logs'])
        downloaded = Path(state['jobs'][1]['filepath'])
        self.assertEqual(downloaded.read_bytes(), fixture.read_bytes())
        modified = downloaded.stat().st_mtime_ns
        self.manager.start([base + '/sample.mp4'], self.options)
        wait_until(lambda: not self.manager.snapshot()['busy'], timeout=20)
        self.assertEqual(self.manager.snapshot()['jobs'][0]['status'], 'done', self.manager.snapshot()['logs'])
        self.assertEqual(downloaded.stat().st_mtime_ns, modified)


if __name__ == '__main__':
    unittest.main()
