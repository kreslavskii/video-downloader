"""Последовательная очередь yt-dlp, независимая от интерфейса."""

from collections import deque
from dataclasses import dataclass, replace
from datetime import timedelta
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit


BASE_DIR = Path(__file__).resolve().parent


@dataclass(frozen=True)
class DownloadOptions:
    output_dir: str
    quality: str = 'best'
    container: str = 'mp4'
    cookies: str = ''


def validate_options(urls: list[str], options: DownloadOptions) -> DownloadOptions:
    if not urls:
        raise ValueError('Добавьте хотя бы одну ссылку.')
    for url in urls:
        try:
            parsed = urlsplit(url)
            valid = parsed.scheme in ('http', 'https') and parsed.hostname and parsed.port != 0
        except ValueError:
            valid = False
        if not valid or any(char.isspace() for char in url):
            raise ValueError(f'Нужна ссылка HTTP или HTTPS без пробелов: {url}')
    if options.quality not in ('best', '1080', '720', '480', 'audio'):
        raise ValueError('Выберите качество из списка.')
    if options.container not in ('auto', 'mp4', 'mkv'):
        raise ValueError('Выберите формат из списка.')
    if importlib.util.find_spec('yt_dlp') is None:
        raise ValueError('Не найден yt-dlp. Запустите start.bat для установки зависимостей.')
    if options.quality != 'best' or options.container != 'auto':
        if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
            raise ValueError('Для этих настроек нужны ffmpeg и ffprobe в PATH. '
                             'Без них выберите «Лучшее» и выходной формат «Исходный».')
    cookies = options.cookies.strip().strip('"')
    if cookies:
        cookie_path = Path(cookies).expanduser()
        if not cookie_path.is_absolute():
            cookie_path = BASE_DIR / cookie_path
        if not cookie_path.is_file():
            raise ValueError('Файл cookies не найден.')
        with cookie_path.open('r', encoding='utf-8-sig') as stream:
            header = stream.readline()
        if 'Netscape HTTP Cookie File' not in header and 'HTTP Cookie File' not in header:
            raise ValueError('Нужен файл cookies.txt в формате Netscape.')
        cookies = str(cookie_path.resolve())
    if not options.output_dir.strip():
        raise ValueError('Укажите папку для сохранения.')
    output = Path(options.output_dir.strip().strip('"')).expanduser()
    if not output.is_absolute():
        output = BASE_DIR / output
    output.mkdir(parents=True, exist_ok=True)
    return replace(options, output_dir=str(output.resolve()), cookies=cookies)


def build_command(url: str, options: DownloadOptions, template: str | None = None) -> list[str]:
    command = [
        sys.executable, '-B', '-m', 'yt_dlp', '--ignore-config', '--no-playlist', '--playlist-items', '1',
        '--newline', '--no-colors', '--encoding', 'utf-8', '--no-simulate',
        '--progress', '--progress-delta', '0.5', '--socket-timeout', '30',
        '--retries', '3', '--fragment-retries', '3', '--abort-on-unavailable-fragments',
        '--windows-filenames', '--trim-filenames', '160', '--continue', '--no-overwrites',
        '--paths', options.output_dir,
        '--output', template or '%(title).150B [%(id)s].%(ext)s',
        '--print', 'before_dl:__MEDIA__%(.{duration,is_live})j',
        '--print', 'before_dl:__TITLE__%(title)j',
        '--print', 'after_move:__FILE__%(filepath)j',
        '--progress-template', 'download:__PROGRESS__'
        '%(progress.{status,downloaded_bytes,total_bytes,total_bytes_estimate,speed,eta})j',
        '--progress-template', 'postprocess:__POSTPROCESS__',
    ]
    if options.cookies:
        command += ['--cookies', options.cookies]
    if options.quality == 'audio':
        command += ['--format', 'bestaudio/best', '--extract-audio', '--audio-format', 'mp3']
    else:
        if options.quality == 'best':
            selection = ('bv*+ba/b' if shutil.which('ffmpeg') and shutil.which('ffprobe')
                         else 'b[vcodec!=none][acodec!=none]')
        else:
            selection = f'bv*[height<={options.quality}]+ba/b[height<={options.quality}]'
        command += ['--format', selection]
        if options.container != 'auto':
            command += ['--recode-video', options.container]
    return command + ['--', url]


def resolve_smotrim(url: str) -> tuple[str, str, str] | None:
    host = (urlsplit(url).hostname or '').lower()
    if host != 'smotrim.ru' and not host.endswith('.smotrim.ru'):
        return None
    spec = importlib.util.spec_from_file_location('smotrim_downloader', BASE_DIR / 'smotrim_download.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    video_id = module.extract_video_id(url)
    title, stream_url = module.get_video_info(video_id)
    template = f'{module.safe_filename(title).replace("%", "%%")} [{video_id}].%(ext)s'
    return title, stream_url, template


class DownloadManager:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._cancel = threading.Event()
        self._worker: threading.Thread | None = None
        self._cancel_worker: threading.Thread | None = None
        self._process: subprocess.Popen | None = None
        self._busy = False
        self._jobs: list[dict] = []
        self._logs: deque[str] = deque(maxlen=300)

    def snapshot(self) -> dict:
        with self._lock:
            return {'busy': self._busy, 'jobs': [job.copy() for job in self._jobs], 'logs': list(self._logs)}

    def start(self, urls: list[str], options: DownloadOptions) -> None:
        urls = list(dict.fromkeys(url.strip() for url in urls if url.strip()))
        with self._lock:
            if self._busy:
                raise ValueError('Дождитесь завершения текущей очереди или отмените её.')
            options = validate_options(urls, options)
            self._cancel.clear()
            self._cancel_worker = None
            self._logs.clear()
            self._jobs = [dict(id=str(i), url=url, title=url, status='queued', progress=None,
                               detail='Ожидает очереди', filepath=None) for i, url in enumerate(urls)]
            self._busy = True
            self._worker = threading.Thread(target=self._run, args=(options,), daemon=True)
            self._worker.start()

    def cancel(self) -> None:
        with self._lock:
            if not self._busy or self._cancel.is_set():
                return
            self._cancel.set()
            self._logs.append('Отмена очереди…')
            process = self._process
            if process is not None:
                self._cancel_worker = threading.Thread(target=self._terminate, args=(process,), daemon=True)
                self._cancel_worker.start()

    @staticmethod
    def _terminate(process: subprocess.Popen) -> None:
        if process.poll() is not None:
            return
        try:
            if os.name == 'nt':
                subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NO_WINDOW, timeout=10)
            else:
                os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
        except (OSError, subprocess.TimeoutExpired):
            if process.poll() is None:
                process.kill()

    def close(self) -> None:
        self.cancel()
        if self._worker:
            self._worker.join(timeout=5)

    def _update(self, job: dict, **values) -> None:
        with self._lock:
            job.update(values)

    def _read_line(self, job: dict, line: str, keep_title: bool = False) -> None:
        if line.startswith('__MEDIA__'):
            data = json.loads(line[len('__MEDIA__'):])
            duration = data.get('duration')
            expected = (duration if not data.get('is_live') and isinstance(duration, (int, float))
                        and math.isfinite(duration) and duration > 0 else None)
            self._update(job, expected_duration=expected)
            if expected is not None:
                with self._lock:
                    self._logs.append(f'Длительность источника: {timedelta(seconds=round(expected))}')
        elif line.startswith('__TITLE__'):
            if not keep_title:
                self._update(job, title=json.loads(line[len('__TITLE__'):]))
        elif line.startswith('__FILE__'):
            self._update(job, filepath=json.loads(line[len('__FILE__'):]))
        elif line.startswith('__POSTPROCESS__'):
            self._update(job, progress=None, detail='Обработка файла…')
        elif line.startswith('__PROGRESS__'):
            data = json.loads(line[len('__PROGRESS__'):])
            downloaded = data.get('downloaded_bytes')
            total = data.get('total_bytes') or data.get('total_bytes_estimate')
            progress = min(downloaded / total, 1.0) if (
                isinstance(downloaded, (int, float)) and isinstance(total, (int, float)) and total > 0
            ) else None
            parts = ['Скачивание']
            if progress is not None:
                parts.append(f'{progress:.0%}')
            speed, eta = data.get('speed'), data.get('eta')
            if isinstance(speed, (int, float)):
                parts.append(f'{speed / 1024 / 1024:.1f} МБ/с')
            if isinstance(eta, (int, float)):
                parts.append(f'осталось {int(eta) // 60}:{int(eta) % 60:02d}')
            detail = 'Поток скачан, завершение обработки…' if data.get('status') == 'finished' else ' · '.join(parts)
            self._update(job, progress=progress, detail=detail)
        else:
            with self._lock:
                self._logs.append(line)
                if line.startswith('ERROR:'):
                    job['detail'] = line.removeprefix('ERROR:').strip()

    def _execute(self, job: dict, command: list[str], keep_title: bool = False,
                 output: list[str] | None = None) -> tuple[int, bool, bool]:
        extraction_failed, started = False, False
        # Проверка отмены и публикация процесса неделимы для cancel().
        with self._lock:
            if self._cancel.is_set():
                return 1, False, False
            process = subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, text=True, encoding='utf-8', errors='replace',
                env={**os.environ, 'PYTHONUTF8': '1', 'PYTHONUNBUFFERED': '1'},
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
                start_new_session=os.name != 'nt',
            )
            self._process = process
        try:
            for line in process.stdout:
                line = line.strip()
                if line:
                    if output is not None:
                        output.append(line)
                        continue
                    started |= line.startswith(('__TITLE__', '__PROGRESS__', '__FILE__', '__POSTPROCESS__'))
                    if line.startswith('ERROR:'):
                        extraction_failed |= any(text in line.lower() for text in (
                            'unsupported url', 'unable to extract', 'no video formats found',
                            'no video could be found', 'did not find any video', 'no suitable extractor',
                            'no playable video found',
                        ))
                    try:
                        self._read_line(job, line, keep_title=keep_title)
                    except json.JSONDecodeError:
                        with self._lock:
                            self._logs.append(f'Не удалось прочитать сообщение загрузчика: {line}')
            returncode = process.wait()
        finally:
            if process.poll() is None:
                self._terminate(process)
            process.stdout.close()
            # taskkill may still be stopping Chromium after the helper exits.
            if self._cancel_worker:
                self._cancel_worker.join(timeout=15)
            with self._lock:
                self._process = None
        return returncode, extraction_failed, started

    def _verify_duration(self, job: dict) -> None:
        expected = job.get('expected_duration')
        if expected is None:
            return
        ffprobe = shutil.which('ffprobe')
        if not ffprobe:
            with self._lock:
                self._logs.append('Проверка длительности пропущена: ffprobe не найден.')
            return
        self._update(job, progress=None, detail='Проверка длительности файла…')
        output = []
        code, _, _ = self._execute(job, [ffprobe, '-v', 'error', '-show_entries', 'format=duration',
                                       '-of', 'json', job['filepath']], output=output)
        if self._cancel.is_set():
            return
        try:
            actual = float(json.loads('\n'.join(output))['format']['duration'])
            if code or not math.isfinite(actual) or actual <= 0:
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise RuntimeError('Не удалось проверить длительность итогового файла. '
                               'Файл оставлен в папке загрузки.') from None
        self._update(job, actual_duration=actual)
        with self._lock:
            self._logs.append(f'Длительность файла: {timedelta(seconds=round(actual))}')
        # Metadata often has integer seconds; allow rounding and encoder padding.
        if actual + 2 < expected:
            raise RuntimeError(
                f'Файл неполный: {timedelta(seconds=round(actual))} '
                f'вместо {timedelta(seconds=round(expected))}. '
                'Файл сохранён для проверки. Для повторной загрузки выберите другую папку '
                'или переименуйте этот файл.')

    def _download_with_browser(self, job: dict, options: DownloadOptions) -> int:
        from yt_dlp.utils import sanitize_filename

        self._update(job, detail='Автоматический поиск видео в браузере…', progress=None)
        temp_root = BASE_DIR / 'runtime' / 'temp'
        temp_root.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix='browser-', dir=temp_root)
        directory = temporary.name
        try:
            result_path = Path(directory) / 'result.json'
            command = [sys.executable, '-B', str(BASE_DIR / 'browser_capture.py'),
                       job['url'], '--output', str(result_path)]
            if options.cookies:
                command += ['--cookies', options.cookies]
            code, _, _ = self._execute(job, command)
            if code or self._cancel.is_set():
                return code or 1
            result = json.loads(result_path.read_text(encoding='utf-8'))
            title = result['title'] or job['url']
            video_id = hashlib.sha256(job['url'].encode()).hexdigest()[:10]
            template = f'{sanitize_filename(title).replace("%", "%%")} [{video_id}].%(ext)s'
            self._update(job, title=title)
            browser_options = replace(options, cookies=str(result_path.with_suffix('.cookies.txt')))
            for candidate in result['candidates']:
                if self._cancel.is_set():
                    return 1
                self._update(job, detail='Загрузка найденного видео…')
                command = build_command(candidate['url'], browser_options, template)[:-2]
                headers = {'Referer': candidate['referer'], 'User-Agent': candidate['user_agent']}
                if candidate.get('origin'):
                    headers['Origin'] = candidate['origin']
                for name, value in headers.items():
                    command += ['--add-headers', f'{name}:{value}']
                if candidate['kind'] == 'file':
                    # Browser metadata preserves quality limits for direct files.
                    media_format = {key: candidate[key] for key in ('url', 'width', 'height', 'ext')
                                    if candidate.get(key)}
                    media_format['http_headers'] = headers
                    info_path = Path(directory) / 'video.info.json'
                    info_path.write_text(json.dumps(dict(id=video_id, title=title, formats=[media_format])),
                                         encoding='utf-8')
                    command += ['--load-info-json', str(info_path)]
                else:
                    command += ['--', candidate['url']]
                code, _, started = self._execute(job, command, keep_title=True)
                if code == 0 or started:
                    return code
            return code
        finally:
            # Windows may release browser files shortly after its processes exit.
            for attempt in range(30):
                try:
                    temporary.cleanup()
                    break
                except PermissionError:
                    if attempt == 29:
                        with self._lock:
                            self._logs.append(f'Не удалось очистить временную папку: {directory}')
                        raise
                    time.sleep(0.1)

    def _download(self, job: dict, options: DownloadOptions) -> None:
        self._update(job, status='running', detail='Получение информации о видео…')
        with self._lock:
            self._logs.append(f'Ссылка: {job["url"]}')
            self._logs.append('Загрузка через yt-dlp; браузер используется только при ошибке распознавания.')
        resolved = resolve_smotrim(job['url'])
        url, template = job['url'], None
        if resolved:
            title, url, template = resolved
            self._update(job, title=title)
        command = build_command(url, options, template)
        returncode, extraction_failed, started = self._execute(job, command, keep_title=resolved is not None)
        if returncode and extraction_failed and not started and not self._cancel.is_set():
            returncode = self._download_with_browser(job, options)
        if self._cancel.is_set():
            return
        if returncode:
            detail = job['detail']
            if not detail or detail.startswith(('Получение', 'Скачивание', 'Поток', 'Обработка')):
                detail = f'Загрузчик завершился с кодом {returncode}. Подробности в журнале.'
            self._update(job, status='error', detail=detail)
        elif not job['filepath'] or not Path(job['filepath']).is_file():
            self._update(job, status='error', detail='Загрузчик не создал итоговый файл. Проверьте журнал.')
        else:
            self._verify_duration(job)
            if not self._cancel.is_set():
                self._update(job, status='done', progress=1.0, detail='Сохранено')

    def _run(self, options: DownloadOptions) -> None:
        try:
            for job in self._jobs:
                if self._cancel.is_set():
                    break
                try:
                    self._download(job, options)
                except Exception as error:
                    if not self._cancel.is_set():
                        self._update(job, status='error', detail=str(error))
                        with self._lock:
                            self._logs.append(f'Ошибка: {error}')
        finally:
            with self._lock:
                for job in self._jobs:
                    if job['status'] in ('queued', 'running'):
                        job.update(status='cancelled', detail='Отменено', progress=None)
                self._busy = False
