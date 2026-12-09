"""Локальный интерфейс загрузчика. Запуск: start.bat или python app.py."""

import argparse
import asyncio
from contextlib import suppress
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys

from download_manager import BASE_DIR, DownloadManager, DownloadOptions

os.environ.setdefault('NICEGUI_STORAGE_PATH', str(BASE_DIR / '.nicegui'))

from nicegui import app, ui


def choose_port(preferred: int = 8080, host: str = '127.0.0.1') -> int:
    """Вернуть preferred, если свободен, иначе следующий свободный порт до 8999."""
    for port in range(preferred, 9000):
        with suppress(OSError):
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.bind((host, port))
                return port
    raise OSError(f'Нет свободного порта начиная с {preferred}')


manager = DownloadManager()
app.on_shutdown(manager.close)

STATUS = {
    'queued': ('В очереди', 'schedule', '#5b6963'),
    'running': ('Загружается', 'downloading', '#4f747b'),
    'done': ('Готово', 'check_circle', '#58765e'),
    'error': ('Ошибка', 'error_outline', '#a45e68'),
    'cancelled': ('Отменено', 'cancel', '#5b6963'),
}

CSS = '''
body { background: #e3e5da; color: #343d42; font-family: "Segoe UI", sans-serif; font-size: 16px; }
.nicegui-content { padding: 0; }
.shell { width: min(1280px, 100%); margin: 0 auto; padding: 36px 32px 28px; gap: 28px; }
.topbar { width: 100%; align-items: center; justify-content: space-between; gap: 16px; }
.brand-mark { background: #68658d; color: #fffff0; border-radius: 14px; padding: 12px; }
.eyebrow { font-size: 13px; font-weight: 600; letter-spacing: .08em; color: #5b6963; text-transform: uppercase; }
.page-title { font-size: 32px; line-height: 1.1; font-weight: 700; letter-spacing: -.025em; margin: 0; }
.subtitle { color: #5b6963; line-height: 1.4; }
.workspace { display: grid; grid-template-columns: minmax(320px, 420px) minmax(0, 1fr); gap: 24px; width: 100%; align-items: start; }
.panel { width: 100%; min-width: 0; border: 1px solid #ced3c5; border-radius: 18px; background: #fafaeb; box-shadow: 0 4px 20px #343e4505; padding: 24px; gap: 20px; }
.section-title { font-size: 20px; font-weight: 650; margin: 0; }
.muted { color: #5b6963; font-size: 14px; line-height: 1.5; }
.q-field { font-size: 16px; }
.q-field--outlined .q-field__control { border-radius: 10px; background: #fffff7; }
.q-btn { border-radius: 10px; text-transform: none; font-weight: 600; font-size: 14px; }
.primary-action { min-height: 48px; font-size: 16px; }
.format-fields { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); width: 100%; gap: 12px; }
.empty-queue { align-items: center; text-align: center; padding: 64px 16px; gap: 14px; width: 100%; }
.empty-icon { border-radius: 22px; background: #e0e9e0; padding: 22px; color: #6f8d8b; }
.job-card { width: 100%; padding: 18px; border-radius: 12px; border: 1px solid #ced3c5; gap: 10px; box-shadow: none; }
.job-title { font-size: 16px; font-weight: 600; overflow-wrap: anywhere; }
.job-url { color: #5b6963; font-size: 13px; overflow-wrap: anywhere; }
.job-detail { font-size: 14px; color: #4f747b; overflow-wrap: anywhere; }
.error-box { background: #f3e1dd; border-radius: 10px; padding: 12px 14px; color: #8d4f5b; width: 100%; font-size: 14px; }
.log-view { background: #343e45; color: #fffff0; border-radius: 10px; font-size: 13px; }
.q-card { background: #fafaeb; color: #343d42; }
.q-menu { background: #fffff7; color: #343d42; }
@layer theme {
  body .bg-white { background-color: #fafaeb !important; }
  body .text-white { color: #fffff0 !important; }
  body .text-slate-500 { color: #5b6963 !important; }
  body .border-slate-200 { border-color: #ced3c5 !important; }
  .q-notification.bg-warning { color: #343d42 !important; }
}
.q-field__native, .q-field__input { color: #343d42; }
.q-field__label, .q-field__marginal { color: #5b6963; }
.q-field--outlined .q-field__control:before { border-color: #bec8b8; }
.q-field--outlined .q-field__control:hover:before { border-color: #8b9e91; }
::selection { background: #d6d0e5; color: #343d42; }
@media (max-width: 850px) {
  .topbar { flex-direction: column; align-items: stretch; }
  .workspace { grid-template-columns: minmax(0, 1fr); }
  .shell { padding: 24px 16px; gap: 22px; }
  .page-title { font-size: 28px; }
  .panel { padding: 20px; }
}
@media (max-width: 450px) { .format-fields { grid-template-columns: minmax(0, 1fr); } }
'''


def open_folder(path: str) -> None:
    try:
        folder = Path(path.strip().strip('"')).expanduser()
        if not folder.is_absolute():
            folder = BASE_DIR / folder
        if not folder.is_dir():
            raise ValueError('Папка ещё не создана. Она появится при начале загрузки.')
        if os.name != 'nt':
            raise ValueError(f'Папка с файлами: {folder.resolve()}')
        os.startfile(str(folder.resolve()))
    except (OSError, ValueError) as error:
        ui.notify(str(error), type='warning')


async def choose_folder(path: str) -> str | None:
    if os.name != 'nt':
        raise ValueError('Окно выбора папки доступно в Windows.')
    folder = Path(path.strip().strip('"') or BASE_DIR).expanduser()
    if not folder.is_absolute():
        folder = BASE_DIR / folder
    folder = next((parent for parent in (folder, *folder.parents) if parent.is_dir()), BASE_DIR)
    process = await asyncio.create_subprocess_exec(
        sys.executable, '-B', '-X', 'utf8', str(BASE_DIR / 'folder_picker.py'), str(folder.resolve()),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    try:
        output, _ = await process.communicate()
        if process.returncode:
            raise OSError('Не удалось открыть окно выбора папки.')
        return output.decode('utf-8-sig').strip() or None
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()


@ui.page('/')
def index() -> None:
    ui.colors(primary='#68658d', secondary='#4f747b', accent='#8b7394', dark='#343e45',
              positive='#58765e', negative='#a45e68', info='#4f747b', warning='#d8c78f')
    ui.add_css(CSS)
    controls = []
    cards = {}
    previous = {'busy': False, 'logs': None, 'signature': None, 'choosing_folder': False}

    async def browse_folder() -> None:
        if previous['choosing_folder'] or manager.snapshot()['busy']:
            return
        previous['choosing_folder'] = True
        sync()
        try:
            selected = await choose_folder(output.value or '')
            if selected:
                output.set_value(selected)
        except (OSError, ValueError, RuntimeError) as error:
            ui.notify(str(error), type='warning')
        finally:
            previous['choosing_folder'] = False
            sync()

    def update_default_folder() -> None:
        use_default.set_value(output.value == app.storage.general.get('output_dir'))

    def save_default_folder(event) -> None:
        if not event.args:
            app.storage.general.pop('output_dir', None)
            return
        try:
            value = (output.value or '').strip().strip('"')
            if not value:
                raise ValueError('Укажите папку для сохранения.')
            folder = Path(value).expanduser()
            if not folder.is_absolute():
                folder = BASE_DIR / folder
            folder = folder.resolve()
            if folder.exists() and not folder.is_dir():
                raise ValueError('Укажите папку, а не файл.')
            app.storage.general['output_dir'] = str(folder)
            output.set_value(str(folder))
            ui.notify('Папка по умолчанию сохранена.', type='positive')
        except (OSError, ValueError, RuntimeError) as error:
            update_default_folder()
            ui.notify(str(error), type='warning')

    def start_downloads() -> None:
        try:
            manager.start(
                (urls.value or '').splitlines(),
                DownloadOptions(output_dir=output.value or '',
                                quality='audio' if container.value == 'mp3' else quality.value,
                                container='auto' if container.value == 'mp3' else container.value,
                                cookies=cookies.value or ''),
            )
            error_label.set_visibility(False)
        except (OSError, ValueError, UnicodeError) as error:
            error_label.set_text(str(error))
            error_label.set_visibility(True)
        sync()

    def stop_downloads() -> None:
        manager.cancel()
        cancel_button.disable()
        cancel_button.set_text('Отмена…')

    def format_changed() -> None:
        quality.set_enabled(container.value != 'mp3' and not manager.snapshot()['busy'])
        if container.value == 'mp3':
            format_hint.set_text('Сохранится только аудиодорожка в MP3.')
        elif container.value == 'auto':
            format_hint.set_text('Файл сохранится в исходном формате без конвертации.')
        else:
            format_hint.set_text(f'Если исходный формат отличается, видео будет преобразовано в {container.value.upper()}.')

    def open_result(job_id: str) -> None:
        job = next((item for item in manager.snapshot()['jobs'] if item['id'] == job_id), None)
        if job and job['filepath']:
            open_folder(str(Path(job['filepath']).parent))

    with ui.column().classes('shell'):
        with ui.row().classes('topbar'):
            with ui.row().classes('items-center gap-4 flex-nowrap flex-1 min-w-0'):
                ui.icon('play_arrow', size='28px').classes('brand-mark shrink-0')
                with ui.column().classes('gap-0 min-w-0'):
                    ui.label('Сохраните видео по ссылке').classes('page-title').props('role=heading aria-level=1')
                    ui.label('Добавьте ссылки, выберите настройки и запустите загрузку. Файлы сохранятся в указанной папке.').classes('subtitle')
            with ui.row().classes('items-center gap-2 text-slate-500'):
                ui.icon('computer', size='20px')
                ui.label('На этом компьютере').classes('text-sm')

        with ui.element('main').classes('workspace'):
            with ui.card().classes('panel'):
                ui.label('Новая загрузка').classes('section-title')
                urls = ui.textarea('Ссылки на видео', placeholder='Вставьте ссылки — по одной на строку').props('outlined autogrow rows=4').classes('w-full')
                controls.append(urls)
                ui.label('По одной ссылке на строку. Источник определяется автоматически.').classes('muted -mt-3')
                with ui.element('div').classes('format-fields'):
                    quality = ui.select({'best': 'Лучшее', '1080': 'До 1080p', '720': 'До 720p', '480': 'До 480p'},
                                        value='best', label='Качество').props('outlined').classes('flex-1 min-w-0')
                    container = ui.select({'mp4': 'MP4', 'mkv': 'MKV', 'mp3': 'MP3', 'auto': 'Исходный'},
                                          value='mp4', label='Выходной формат', on_change=format_changed).props('outlined').classes('flex-1 min-w-0')
                controls += [quality, container]
                format_hint = ui.label('Если исходный формат отличается, видео будет преобразовано в MP4.').classes('muted -mt-3')
                output = ui.input('Папка для сохранения',
                                  value=app.storage.general.get('output_dir', str(BASE_DIR / 'downloads'))).props('outlined').classes('w-full')
                with output.add_slot('append'):
                    browse_button = ui.button(icon='folder_open', on_click=browse_folder).props(
                        'flat round dense color=secondary aria-label="Выбрать папку…"')
                    browse_button.tooltip('Выбрать папку…')
                use_default = ui.checkbox('Использовать по умолчанию',
                                          value='output_dir' in app.storage.general).classes('-mt-3')
                # Only a user toggle changes the saved preference; editing the path does not.
                use_default.on('update:model-value', save_default_folder, [None])
                output.on_value_change(update_default_folder)
                controls += [output, use_default, browse_button]
                ui.button('Открыть папку', icon='folder_open', on_click=lambda: open_folder(output.value or '')).props('flat dense color=secondary').classes('-mt-3')
                with ui.expansion('Авторизация', icon='key').classes('w-full'):
                    cookies = ui.input('Путь к cookies.txt', placeholder=r'C:\Users\…\cookies.txt').props('outlined').classes('w-full mt-3')
                    controls.append(cookies)
                    ui.label('При необходимости укажите файл cookies в формате Netscape для доступа к видео из вашего аккаунта.').classes('muted mt-2')
                error_label = ui.label('').classes('error-box').props('role=alert')
                error_label.set_visibility(False)
                start_button = ui.button('Скачать', icon='download', on_click=start_downloads).props('unelevated').classes('w-full primary-action')
                controls.append(start_button)
                ui.label('Ссылки обрабатываются по очереди. Доступность видео зависит от источника и авторизации.').classes('muted')

            with ui.column().classes('w-full gap-5 min-w-0'):
                with ui.card().classes('panel'):
                    with ui.row().classes('w-full items-center justify-between gap-2'):
                        with ui.column().classes('gap-1'):
                            ui.label('Загрузки').classes('section-title')
                            summary = ui.label('Очередь пуста').classes('muted')
                        cancel_button = ui.button('Отменить очередь', icon='stop_circle', on_click=stop_downloads).props('flat color=negative')
                        cancel_button.set_visibility(False)
                    with ui.column().classes('empty-queue') as empty:
                        ui.icon('video_library', size='42px').classes('empty-icon')
                        ui.label('Здесь появятся ваши загрузки').classes('text-lg font-semibold')
                        ui.label('Вставьте ссылку в поле для загрузки.\nВо время загрузки здесь будут видны прогресс и скорость.').classes('muted whitespace-pre-line')
                    queue = ui.column().classes('w-full gap-3')
                with ui.expansion('Журнал загрузки', icon='terminal').classes('w-full bg-white rounded-xl border border-slate-200'):
                    log = ui.log(max_lines=300).classes('w-full h-64 log-view')

        with ui.row().classes('w-full items-center justify-between gap-3'):
            if shutil.which('ffmpeg') and shutil.which('ffprobe'):
                with ui.row().classes('items-center gap-2'):
                    ui.icon('check_circle', color='positive', size='18px')
                    ui.label('FFmpeg готов к работе').classes('muted')
            else:
                ui.label('FFmpeg не найден: доступны готовые файлы с видео и звуком. Для остальных режимов установите ffmpeg и ffprobe в PATH.').classes('muted')
            ui.label('Закрытие вкладки не останавливает очередь. Для выхода нажмите Ctrl+C в окне запуска.').classes('muted')

    def sync() -> None:
        state = manager.snapshot()
        jobs, busy = state['jobs'], state['busy']
        form_busy = busy or previous['choosing_folder']
        for control in controls:
            control.set_enabled(not form_busy)
        quality.set_enabled(not form_busy and container.value != 'mp3')
        cancel_button.set_visibility(busy)
        if busy and not previous['busy']:
            cancel_button.enable()
            cancel_button.set_text('Отменить очередь')
        start_button.set_text('Загрузка…' if busy else 'Скачать')
        done = sum(job['status'] == 'done' for job in jobs)
        errors = sum(job['status'] == 'error' for job in jobs)
        cancelled = sum(job['status'] == 'cancelled' for job in jobs)
        summary.set_text('Очередь пуста' if not jobs else
                         f'Сохранено {done} из {len(jobs)}' + (f' · ошибок: {errors}' if errors else '') +
                         (f' · отменено: {cancelled}' if cancelled else ''))
        empty.set_visibility(not jobs)
        signature = tuple((job['id'], job['url']) for job in jobs)
        if signature != previous['signature']:
            queue.clear()
            cards.clear()
            with queue:
                for job in jobs:
                    with ui.card().classes('job-card'):
                        with ui.row().classes('w-full items-center justify-between flex-nowrap'):
                            title = ui.label(job['title']).classes('job-title min-w-0')
                            badge = ui.badge().props('outline').classes('shrink-0 text-xs')
                        url = ui.label(job['url']).classes('job-url')
                        progress = ui.linear_progress(value=0, show_value=False).props('rounded').classes('w-full')
                        detail = ui.label().classes('job-detail')
                        filepath = ui.label().classes('job-url')
                        folder = ui.button('Показать в папке', icon='folder_open',
                                           on_click=lambda job_id=job['id']: open_result(job_id)).props('flat dense')
                    cards[job['id']] = (title, badge, url, progress, detail, filepath, folder)
            previous['signature'] = signature
        for job in jobs:
            title, badge, url, progress, detail, filepath, folder = cards[job['id']]
            label, _, color = STATUS[job['status']]
            title.set_text(job['title'])
            badge.set_text(label)
            badge.style(f'color: {color}')
            url.set_visibility(job['title'] != job['url'])
            progress.set_visibility(job['status'] == 'running')
            progress.set_value(job['progress'] or 0)
            progress.props('indeterminate' if job['progress'] is None else 'indeterminate=false')
            detail.set_text(job['detail'])
            filepath.set_text(job['filepath'] or '')
            filepath.set_visibility(job['status'] == 'done')
            folder.set_visibility(job['status'] == 'done')
        if state['logs'] != previous['logs']:
            log.clear()
            for line in state['logs']:
                log.push(line)
            previous['logs'] = state['logs']
        if previous['busy'] and not busy:
            ui.notify(f'Очередь завершена. Сохранено: {done}, ошибок: {errors}, отменено: {cancelled}.',
                      type='warning' if errors or cancelled else 'positive')
        previous['busy'] = busy

    sync()
    ui.timer(0.5, sync)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Локальный интерфейс загрузки видео')
    parser.add_argument('--port', type=int, default=8080,
                        help='Предпочтительный порт (если занят, берётся следующий свободный)')
    parser.add_argument('--no-browser', action='store_true', help='Не открывать вкладку автоматически')
    args = parser.parse_args()
    port = choose_port(args.port)
    if port != args.port:
        print(f'Порт {args.port} занят, используем {port}.')
    ui.run(host='127.0.0.1', port=port, title='Загрузка видео', favicon='⬇',
           language='ru', reload=False, show=not args.no_browser)
