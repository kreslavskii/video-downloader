"""Проверки браузерного поиска на локальных страницах с JavaScript и iframe."""

from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from browser_capture import browser_installed
from download_manager import DownloadManager, DownloadOptions


ROOT = Path(__file__).resolve().parents[1]


class PlayerHandler(SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def guess_type(self, path):
        if Path(path).name in ('article', 'player'):
            return 'text/html; charset=utf-8'
        return super().guess_type(path)

    def do_GET(self):
        if self.path == '/article':
            self.server.article_requests += 1
            if 'gate=allowed' not in self.headers.get('Cookie', ''):
                self.send_error(403)
                return
        if self.path.startswith('/media/'):
            if ('session=browser' not in self.headers.get('Cookie', '')
                    or not self.headers.get('Referer', '').endswith('/player')
                    or 'Chrome/' not in self.headers.get('User-Agent', '')):
                self.send_error(403)
                return
        if self.path == '/session':
            self.send_response(200)
            self.send_header('Set-Cookie', 'session=browser; Path=/media; HttpOnly; SameSite=Lax')
            self.end_headers()
            return
        if self.path == '/media/master':
            self.send_response(200)
            self.send_header('Content-Type', 'application/vnd.apple.mpegurl')
            self.end_headers()
            self.wfile.write(b'#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=200000,RESOLUTION=320x240\nlow.m3u8\n'
                            b'#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=1280x720\nhigh.m3u8\n')
            return
        super().do_GET()


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'Нужны FFmpeg и ffprobe')
class BrowserCaptureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            if not browser_installed():
                raise unittest.SkipTest('Выполните python -B browser_capture.py --install-browser')
        except ImportError:
            raise unittest.SkipTest('Нужен Playwright из requirements.txt')

    def setUp(self):
        scratch = ROOT / '_work'
        scratch.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='browser-test-', dir=scratch)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'media').mkdir()
        self.cookies = self.root / 'cookies.txt'
        self.cookies.write_text('# Netscape HTTP Cookie File\n127.0.0.1\tFALSE\t/\tFALSE\t0\tgate\tallowed\n',
                                encoding='utf-8')
        (self.root / 'article').write_text('''<!doctype html><title>Видео из вложенного проигрывателя</title>
            <script>setTimeout(() => {const f = document.createElement('iframe');
            f.width = 800; f.height = 450; f.src = '/player'; document.body.append(f);}, 100);</script>''',
                                         encoding='utf-8')
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), partial(PlayerHandler, directory=str(self.root)))
        self.server.article_requests = 0
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f'http://127.0.0.1:{self.server.server_port}/article'
        self.manager = DownloadManager()
        self.addCleanup(self.manager.close)

    def wait(self, predicate, timeout=45):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.1)
        self.fail(str(self.manager.snapshot()))

    def run_download(self, quality='best'):
        options = DownloadOptions(str(self.root / 'output'), quality=quality, cookies=str(self.cookies))
        self.manager.start([self.url], options)
        self.wait(lambda: not self.manager.snapshot()['busy'])
        state = self.manager.snapshot()
        job = state['jobs'][0]
        self.assertEqual(job['status'], 'done', state['logs'])
        self.assertEqual(job['title'], 'Видео из вложенного проигрывателя')
        self.assertTrue(any('Передача загрузчику' in line for line in state['logs']), state['logs'])
        self.assertFalse(list((ROOT / 'runtime' / 'temp').glob('browser-*')))
        return Path(job['filepath'])

    def test_js_iframe_direct_video_with_cookies_headers_and_conversion(self):
        subprocess.run(['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error',
                        '-f', 'lavfi', '-i', 'color=c=blue:s=128x72:d=0.5',
                        '-f', 'lavfi', '-i', 'sine=frequency=440:duration=0.5',
                        '-c:v', 'libvpx-vp9', '-c:a', 'libopus', '-shortest',
                        str(self.root / 'media' / 'sample.webm')], check=True)
        (self.root / 'player').write_text('''<button aria-label="Play" onclick="start()">Play</button>
            <video width="640" height="360"></video><script>
            async function start() {await fetch('/session'); document.querySelector('video').src =
            '/media/sample.webm';}</script>''', encoding='utf-8')
        result = self.run_download(quality='480')
        self.assertEqual(result.suffix, '.mp4')
        probe = subprocess.run(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', str(result)],
                               check=True, capture_output=True, text=True)
        self.assertEqual({s['codec_name'] for s in json.loads(probe.stdout)['streams']}, {'h264', 'aac'})

    def test_manifest_without_extension_preserves_quality_limit(self):
        for name, size in [('low', '320x240'), ('high', '1280x720')]:
            subprocess.run(['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error',
                            '-f', 'lavfi', '-i', f'color=c=blue:s={size}:d=2',
                            '-f', 'lavfi', '-i', 'sine=frequency=440:duration=2',
                            '-c:v', 'libx264', '-c:a', 'aac', '-shortest', '-f', 'hls',
                            str(self.root / 'media' / f'{name}.m3u8')], check=True)
        (self.root / 'player').write_text('''<button aria-label="Play" onclick="start()">Play</button>
            <script>async function start() {await fetch('/session'); await fetch('/media/master');}</script>''',
                                        encoding='utf-8')
        result = self.run_download(quality='480')
        probe = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
                                '-show_entries', 'stream=height', '-of', 'json', str(result)],
                               check=True, capture_output=True, text=True)
        self.assertEqual(json.loads(probe.stdout)['streams'][0]['height'], 240)

    @unittest.skipUnless(os.name == 'nt', 'Проверка дерева процессов Windows')
    def test_cancel_stops_browser_and_cleans_session(self):
        (self.root / 'player').write_text('<p>Ожидание видео</p>', encoding='utf-8')
        self.manager.start([self.url, self.url + '?next'], DownloadOptions(
            str(self.root / 'output'), cookies=str(self.cookies)))
        self.wait(lambda: self.server.article_requests >= 2)
        process = self.manager._process
        self.assertIsNotNone(process)
        self.manager.cancel()
        self.wait(lambda: not self.manager.snapshot()['busy'], timeout=15)
        self.assertEqual([j['status'] for j in self.manager.snapshot()['jobs']], ['cancelled', 'cancelled'])
        self.assertIsNotNone(process.poll())
        self.assertFalse(list((ROOT / 'runtime' / 'temp').glob('browser-*')))

    def test_http_error_does_not_start_browser(self):
        with patch.object(self.manager, '_download_with_browser') as fallback:
            self.manager.start([self.url], DownloadOptions(str(self.root / 'output')))
            self.wait(lambda: not self.manager.snapshot()['busy'])
            fallback.assert_not_called()
        self.assertEqual(self.manager.snapshot()['jobs'][0]['status'], 'error')


if __name__ == '__main__':
    unittest.main()
