"""Собрать ZIP для Windows x64: python build_portable.py. Только стандартная библиотека."""

from pathlib import Path
import hashlib
import shutil
from zipfile import ZipFile, ZIP_DEFLATED


ROOT = Path(__file__).resolve().parent
APP_FILES = ('app.py', 'download_manager.py', 'browser_capture.py', 'folder_picker.py',
             'smotrim_download.py', 'requirements.txt')
LAUNCHER_FILES = ('start.bat', 'setup.ps1', 'dependencies.json', 'README.md')


def main() -> None:
    output = ROOT / 'portable'
    bundle = output / 'VideoDownloader'
    bundle.mkdir(parents=True, exist_ok=True)
    for name in APP_FILES:
        shutil.copyfile(ROOT / name, bundle / name)
    for name in LAUNCHER_FILES:
        shutil.copyfile(ROOT / 'packaging' / name, bundle / name)
    archive = output / 'VideoDownloader-portable.zip'
    # Explicit file list keeps downloads, cookies and installed runtimes out of the ZIP.
    with ZipFile(archive, 'w', compression=ZIP_DEFLATED) as zipped:
        for name in (*APP_FILES, *LAUNCHER_FILES):
            zipped.write(bundle / name, f'VideoDownloader/{name}')
    checksum = archive.with_suffix('.zip.sha256')
    checksum.write_bytes(f'{hashlib.sha256(archive.read_bytes()).hexdigest()}  {archive.name}\n'.encode('ascii'))
    print(f'Portable folder: {bundle}')
    print(f'Archive: {archive} ({archive.stat().st_size:,} bytes)')
    print(f'SHA-256: {checksum}')


if __name__ == '__main__':
    main()
