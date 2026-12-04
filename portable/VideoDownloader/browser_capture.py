"""Поиск встроенного видео в отдельном браузере без пользовательского профиля."""

import argparse
from http.cookiejar import Cookie, MozillaCookieJar
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parent
PLAY_BUTTONS = ', '.join((
    '.vjs-big-play-button', '.jw-display-icon-container', '.plyr__control--overlaid',
    'button[aria-label="Play" i]', 'button[aria-label="Play video" i]',
    'button[aria-label="Воспроизвести" i]', 'button[title="Воспроизвести" i]',
))


def configure_browser() -> None:
    os.environ.setdefault('PLAYWRIGHT_BROWSERS_PATH', str(ROOT / 'runtime' / 'browser'))


def install_browser() -> None:
    configure_browser()
    print('Подготовка Chromium для автоматического поиска видео…', flush=True)
    subprocess.run([sys.executable, '-B', '-m', 'playwright', 'install', 'chromium', '--no-shell'],
                   check=True)


def browser_installed() -> bool:
    configure_browser()
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        return Path(playwright.chromium.executable_path).is_file()


def load_cookies(context, filename: str) -> None:
    if not filename:
        return
    from yt_dlp.cookies import YoutubeDLCookieJar
    jar = YoutubeDLCookieJar(filename)
    jar.load()
    context.add_cookies([
        dict(name=c.name, value=c.value, domain=c.domain, path=c.path,
             secure=c.secure, httpOnly=c.has_nonstandard_attr('HTTPOnly'),
             expires=c.expires if c.expires is not None else -1)
        for c in jar if not c.is_expired()
    ])


def save_cookies(context, filename: Path) -> None:
    jar = MozillaCookieJar(str(filename))
    for c in context.cookies():
        expires = int(c['expires']) if c['expires'] > 0 else None
        jar.set_cookie(Cookie(
            version=0, name=c['name'], value=c['value'], port=None, port_specified=False,
            domain=c['domain'], domain_specified=c['domain'].startswith('.'),
            domain_initial_dot=c['domain'].startswith('.'), path=c['path'], path_specified=True,
            secure=c['secure'], expires=expires, discard=expires is None,
            comment=None, comment_url=None, rest={'HTTPOnly': ''} if c['httpOnly'] else {},
        ))
    jar.save(ignore_discard=True)


def media_kind(url: str, content_type: str = '') -> str | None:
    parsed = urlsplit(url)
    if parsed.scheme not in ('http', 'https'):
        return None
    suffix = Path(parsed.path).suffix.lower()
    content_type = content_type.split(';')[0].strip().lower()
    if suffix in ('.m3u8', '.mpd') or content_type in (
        'application/vnd.apple.mpegurl', 'application/x-mpegurl', 'application/dash+xml',
        'audio/mpegurl', 'audio/x-mpegurl',
    ):
        return 'manifest'
    if suffix in ('.mp4', '.webm', '.mkv', '.mov') or content_type in (
        'video/mp4', 'video/webm', 'video/x-matroska', 'video/quicktime',
    ):
        # Fragment responses can also have video/mp4 as their MIME type.
        if suffix not in ('.m4s', '.ts', '.cmfv', '.cmfa'):
            return 'file'
    return None


def discover(url: str, output: Path, cookies: str = '') -> None:
    from playwright.sync_api import Error, TimeoutError, sync_playwright
    from yt_dlp.extractor import gen_extractor_classes

    configure_browser()
    if not browser_installed():
        install_browser()
    # The parent owns this directory and removes it even after cancellation.
    for name in ('TEMP', 'TMP', 'TMPDIR'):
        os.environ[name] = str(output.parent)
    extractors = [ie for ie in gen_extractor_classes() if ie.IE_NAME != 'generic']
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel='chromium', headless=True)
        try:
            context = browser.new_context(viewport={'width': 1280, 'height': 900}, accept_downloads=False)
            load_cookies(context, cookies)
            page = context.new_page()
            candidates = {}
            clicked = set()

            def add(candidate_url, kind, referer, headers=None, **metadata):
                if urlsplit(candidate_url).scheme not in ('http', 'https'):
                    return
                item = candidates.setdefault(candidate_url, dict(url=candidate_url, kind=kind,
                                                                  referer=referer))
                if headers:
                    item['referer'] = headers.get('referer', referer)
                    item['origin'] = headers.get('origin', '')
                    item['user_agent'] = headers.get('user-agent', '')
                item.update({key: value for key, value in metadata.items() if value})

            def response_received(response):
                if not 200 <= response.status < 300 or response.request.method != 'GET':
                    return
                kind = media_kind(response.url, response.headers.get('content-type', ''))
                if kind:
                    try:
                        headers = response.request.all_headers()
                        extension = {'video/mp4': 'mp4', 'video/webm': 'webm',
                                     'video/x-matroska': 'mkv', 'video/quicktime': 'mov'}.get(
                                         response.headers.get('content-type', '').split(';')[0])
                        add(response.url, kind, url, headers, ext=extension)
                    except Error:
                        pass

            context.on('response', response_received)
            print('Открывается страница в Chromium; поиск проигрывателя и видеопотоков…', flush=True)
            try:
                response = page.goto(url, wait_until='domcontentloaded', timeout=30000)
                if response and response.status >= 400:
                    raise RuntimeError(f'Страница вернула HTTP {response.status}.')
            except TimeoutError:
                if page.url == 'about:blank':
                    raise RuntimeError('Сайт не ответил браузеру за 30 секунд.') from None

            deadline = time.monotonic() + 20
            media_found_at = None
            while time.monotonic() < deadline:
                for frame in page.frames:
                    try:
                        if frame != page.main_frame:
                            element = frame.frame_element()
                            box = element.bounding_box()
                            if not box or box['width'] < 100 or box['height'] < 60:
                                continue
                            element.scroll_into_view_if_needed(timeout=500)
                            if frame.url not in candidates and any(ie.suitable(frame.url) for ie in extractors):
                                add(frame.url, 'embed', frame.parent_frame.url)
                        videos = frame.evaluate('''() => [...document.querySelectorAll('video')].map(v => {
                            const r = v.getBoundingClientRect();
                            if (!r.width || !r.height) return null;
                            v.muted = true; v.play().catch(() => {});
                            return {url: v.currentSrc || v.src, width: v.videoWidth, height: v.videoHeight,
                                    area: r.width * r.height};
                        }).filter(Boolean)''')
                        for video in videos:
                            kind = media_kind(video['url'])
                            if kind:
                                add(video['url'], kind, frame.url, width=video['width'],
                                    height=video['height'], area=video['area'])
                        if frame not in clicked:
                            button = frame.locator(PLAY_BUTTONS).first
                            if button.count() and button.is_visible():
                                button.click(timeout=750)
                                clicked.add(frame)
                    except Error:
                        # A player may replace its frame while loading.
                        continue
                if any(c['kind'] != 'embed' for c in candidates.values()):
                    media_found_at = media_found_at or time.monotonic()
                    if time.monotonic() - media_found_at >= 3:
                        break
                page.wait_for_timeout(500)

            if not candidates:
                raise RuntimeError('Браузер не обнаружил доступное видео или поддерживаемый проигрыватель.')
            user_agent = page.evaluate('navigator.userAgent')
            ordered = sorted(candidates.values(), key=lambda c: (
                c['kind'] == 'embed', -c.get('area', 0), c['kind'] != 'manifest'))
            for candidate in ordered:
                candidate.setdefault('user_agent', user_agent)
            save_cookies(context, output.with_suffix('.cookies.txt'))
            output.write_text(json.dumps({'title': page.title(), 'candidates': ordered[:5]},
                                         ensure_ascii=False), encoding='utf-8')
            print(f'Найдено вариантов видео: {len(ordered[:5])}. Передача загрузчику…', flush=True)
        finally:
            browser.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('url', nargs='?')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--cookies', default='')
    parser.add_argument('--install-browser', action='store_true')
    args = parser.parse_args()
    try:
        if args.install_browser:
            install_browser()
        else:
            if not args.url or not args.output:
                parser.error('Нужны URL и --output.')
            discover(args.url, args.output, args.cookies)
        return 0
    except Exception as error:
        print(f'ERROR: Автоматический поиск видео: {error}', flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
