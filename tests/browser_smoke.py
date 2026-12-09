"""Ручная сквозная проверка Windows: python tests/browser_smoke.py.

Нужны Playwright с Chromium и FFmpeg. Браузер для проверки устанавливается отдельно.
Сервер запускается через BAT и останавливается в finally.
"""

from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import time
from urllib.request import urlopen

from playwright.sync_api import sync_playwright, expect

from folder_picker_smoke import assert_modern_dialog, user32, wait_for_dialog


ROOT = Path(__file__).resolve().parents[1]


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass


def main():
    scratch = ROOT / '_work'
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='video-ui-test-', dir=scratch) as temp:
        directory = Path(temp)
        fixture = directory / 'sample.mp4'
        subprocess.run(['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error',
                        '-f', 'lavfi', '-i', 'color=c=blue:s=64x64:d=0.25',
                        '-f', 'lavfi', '-i', 'sine=frequency=440:duration=0.25',
                        '-c:v', 'mpeg4', '-c:a', 'aac', '-shortest', str(fixture)], check=True)
        server = ThreadingHTTPServer(('127.0.0.1', 0), partial(QuietHandler, directory=temp))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        for port in range(8700, 8800):
            try:
                with socket.socket() as sock:
                    sock.bind(('127.0.0.1', port))
                break
            except OSError:
                continue
        else:
            raise AssertionError('Нет свободного порта для проверки интерфейса')
        log_path = directory / 'server.log'
        with log_path.open('w', encoding='utf-8') as log:
            command = f'""{ROOT / "start.bat"}" --no-browser --port {port}"'
            process = subprocess.Popen(f'cmd.exe /d /s /c {command}', cwd=temp,
                                       stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                       env={**os.environ, 'PIP_NO_INDEX': '1',
                                            'NICEGUI_STORAGE_PATH': str(directory / 'settings')},
                                       creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                deadline = time.monotonic() + 30
                while True:
                    if process.poll() is not None:
                        raise AssertionError(log_path.read_text(encoding='utf-8', errors='replace'))
                    try:
                        with urlopen(f'http://127.0.0.1:{port}', timeout=1) as response:
                            assert response.status == 200
                        break
                    except OSError:
                        if time.monotonic() > deadline:
                            raise AssertionError(log_path.read_text(encoding='utf-8', errors='replace'))
                        time.sleep(0.2)
                with sync_playwright() as p:
                    browser = p.chromium.launch(headless=True)
                    page = browser.new_page(viewport={'width': 1360, 'height': 1000})
                    errors = []
                    page.on('pageerror', lambda e: errors.append(str(e)))
                    page.goto(f'http://127.0.0.1:{port}', wait_until='networkidle')
                    expect(page.get_by_label('Выходной формат', exact=True)).to_have_value('MP4')
                    output = page.get_by_label('Папка для сохранения')
                    browse = page.get_by_role('button', name='Выбрать папку…', exact=True)
                    expect(browse).to_be_visible()
                    expect(browse).to_be_enabled()
                    use_default = page.get_by_role('checkbox', name='Использовать по умолчанию', exact=True)
                    expect(output).to_have_value(str(ROOT / 'downloads'))
                    expect(use_default).not_to_be_checked()
                    saved_folder = str(directory / 'папка по умолчанию')
                    Path(saved_folder).mkdir()
                    output.fill(str(Path(saved_folder) / 'ещё не создана'))
                    browse.click()
                    expect(browse).to_be_disabled()
                    hwnd = wait_for_dialog(process)
                    assert_modern_dialog(hwnd)
                    assert user32.PostMessageW(user32.GetDlgItem(hwnd, 1), 0xF5, 0, 0)
                    expect(browse).to_be_enabled(timeout=10000)
                    expect(output).to_have_value(saved_folder)
                    browse.click()
                    expect(browse).to_be_disabled()
                    hwnd = wait_for_dialog(process)
                    assert_modern_dialog(hwnd)
                    assert user32.PostMessageW(user32.GetDlgItem(hwnd, 2), 0xF5, 0, 0)
                    expect(browse).to_be_enabled(timeout=10000)
                    expect(output).to_have_value(saved_folder)
                    use_default.click()
                    expect(page.get_by_text('Папка по умолчанию сохранена.', exact=True)).to_be_visible()
                    page.reload(wait_until='networkidle')
                    expect(output).to_have_value(saved_folder)
                    expect(use_default).to_be_checked()
                    output.fill(str(directory / 'разовая загрузка'))
                    expect(use_default).not_to_be_checked()
                    page.reload(wait_until='networkidle')
                    expect(output).to_have_value(saved_folder)
                    output.fill('')
                    use_default.click()
                    expect(page.get_by_text('Укажите папку для сохранения.', exact=True)).to_be_visible()
                    expect(use_default).not_to_be_checked()
                    page.reload(wait_until='networkidle')
                    expect(output).to_have_value(saved_folder)
                    output.fill(str(fixture))
                    use_default.click()
                    expect(page.get_by_text('Укажите папку, а не файл.', exact=True)).to_be_visible()
                    expect(use_default).not_to_be_checked()
                    page.reload(wait_until='networkidle')
                    expect(output).to_have_value(saved_folder)
                    use_default.click()
                    expect(use_default).not_to_be_checked()
                    page.reload(wait_until='networkidle')
                    expect(output).to_have_value(str(ROOT / 'downloads'))
                    expect(use_default).not_to_be_checked()
                    page.get_by_role('button', name='Скачать', exact=True).click()
                    expect(page.locator('.error-box')).to_contain_text('Добавьте хотя бы одну ссылку')
                    page.get_by_label('Папка для сохранения').fill(str(directory / 'загрузки'))
                    source = f'http://127.0.0.1:{server.server_port}'
                    page.get_by_label('Ссылки на видео').fill(source + '/missing.mp4\n' + source + '/sample.mp4')
                    page.get_by_role('button', name='Скачать', exact=True).click()
                    expect(page.get_by_text('Сохранено 1 из 2 · ошибок: 1', exact=True)).to_be_visible(timeout=30000)
                    expect(page.get_by_role('button', name='Показать в папке')).to_be_visible()
                    files = list((directory / 'загрузки').glob('*.mp4'))
                    assert len(files) == 1 and files[0].read_bytes() == fixture.read_bytes()
                    page.reload(wait_until='networkidle')
                    expect(page.get_by_text('Сохранено 1 из 2 · ошибок: 1', exact=True)).to_be_visible()
                    page.get_by_label('Ссылки на видео').fill(source + '/sample.mp4')
                    page.get_by_label('Папка для сохранения').fill(str(directory / 'аудио'))
                    page.get_by_label('Выходной формат', exact=True).click()
                    page.get_by_role('option', name='MP3', exact=True).click()
                    expect(page.get_by_label('Качество', exact=True)).to_be_disabled()
                    page.get_by_role('button', name='Скачать', exact=True).click()
                    expect(page.get_by_text('Сохранено 1 из 1', exact=True)).to_be_visible(timeout=30000)
                    assert list((directory / 'аудио').glob('*.mp3'))
                    page.get_by_label('Выходной формат', exact=True).click()
                    page.get_by_role('option', name='MKV', exact=True).click()
                    expect(page.get_by_label('Качество', exact=True)).to_be_enabled()
                    expect(page.get_by_text('Если исходный формат отличается, видео будет преобразовано в MKV.', exact=True)).to_be_visible()
                    page.set_viewport_size({'width': 390, 'height': 844})
                    expect(browse).to_be_visible()
                    assert not page.evaluate('document.documentElement.scrollWidth > innerWidth'), 'Горизонтальная прокрутка'
                    assert not errors, errors
                    browser.close()
                print('OK: BAT from another directory, offline dependencies, modern folder dialog, default folder, validation, queue, MP3, reload, mobile layout')
            finally:
                subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NO_WINDOW)
                process.wait(timeout=10)
                server.shutdown()
                server.server_close()
        output = log_path.read_text(encoding='utf-8', errors='replace')
        assert 'Traceback' not in output, output


if __name__ == '__main__':
    main()
