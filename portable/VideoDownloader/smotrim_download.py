"""Получение видеопотока через API встроенного проигрывателя."""

import argparse
import json
import re
import shutil
import subprocess
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


API_URL = "https://player-api.smotrim.ru/api/v1/video/{video_id}"


def extract_video_id(url: str) -> str:
    """Извлекает публичный ID видео из поддерживаемой ссылки."""
    parsed = urlparse(url)
    hostname = (parsed.hostname or "").lower()
    if hostname != "smotrim.ru" and not hostname.endswith(".smotrim.ru"):
        raise ValueError("ссылка не поддерживается этим обработчиком")

    match = re.search(r"/video(?:/id)?/(\d+)", parsed.path)
    if not match:
        raise ValueError("в ссылке не найден ID видео")
    return match.group(1)


def get_video_info(video_id: str) -> tuple[str, str]:
    """Возвращает название и актуальную ссылку на HLS-поток."""
    request = Request(
        API_URL.format(video_id=video_id),
        headers={"User-Agent": "Mozilla/5.0"},
    )
    with urlopen(request, timeout=30) as response:
        payload = json.load(response)

    data = payload.get("data") or {}
    stream_url = (data.get("streams") or {}).get("m3u8")
    if not stream_url:
        notice = payload.get("notice") or "видеопоток недоступен"
        raise RuntimeError(notice)

    episode = data.get("episode") or {}
    title = episode.get("title") or f"video_{video_id}"
    return title, stream_url


def safe_filename(value: str) -> str:
    """Создаёт допустимое имя файла для Windows."""
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip(" .")
    return value[:180] or "video"


def main() -> int:
    parser = argparse.ArgumentParser(description="Скачать видео по ссылке")
    parser.add_argument("url", help="Ссылка на страницу видео")
    args = parser.parse_args()

    if not shutil.which("yt-dlp"):
        print("[x] yt-dlp не найден. Установите: winget install yt-dlp.yt-dlp")
        return 1

    try:
        video_id = extract_video_id(args.url)
        title, stream_url = get_video_info(video_id)
    except ValueError as error:
        print(f"[x] Некорректная ссылка: {error}")
        return 1
    except (HTTPError, URLError, TimeoutError) as error:
        print(f"[x] Не удалось получить данные видео: {error}")
        return 1
    except (json.JSONDecodeError, RuntimeError) as error:
        print(f"[x] Ошибка ответа сервера: {error}")
        return 1

    output = f"{safe_filename(title)} [{video_id}].%(ext)s"
    print(f"[*] Видео: {title}")
    print(f"[*] Файл: {output.replace('%(ext)s', 'mp4')}")

    result = subprocess.run(
        ["yt-dlp", "--no-playlist", "-f", "best", "-o", output, stream_url]
    )
    if result.returncode:
        print(f"[x] yt-dlp завершился с кодом {result.returncode}")
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
