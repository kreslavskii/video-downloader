"""Проверка современного диалога Windows: python -B tests/folder_picker_smoke.py.

Необязательные аргументы: путь к Python и путь к folder_picker.py.
Проверка открывает системное окно и нажимает его кнопки автоматически.
"""

import ctypes
from ctypes import wintypes
from pathlib import Path
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
user32 = ctypes.WinDLL('user32', use_last_error=True)
CALLBACK = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [CALLBACK, wintypes.LPARAM]
user32.EnumChildWindows.argtypes = [wintypes.HWND, CALLBACK, wintypes.LPARAM]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetDlgItem.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetDlgItem.restype = wintypes.HWND
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]


def window_class(hwnd) -> str:
    value = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, value, len(value))
    return value.value


def wait_for_dialog(process):
    # Follow BAT launchers and Python redirectors; interact only with this test's windows.
    command = (f'$pending = @({process.pid}); while ($pending.Count) {{ $next = @(); '
               'foreach ($parentId in $pending) { $next += @(Get-CimInstance Win32_Process '
               '-Filter "ParentProcessId=$parentId" | Select-Object -ExpandProperty ProcessId) }; '
               '$next; $pending = $next }')
    children = subprocess.check_output(['powershell.exe', '-NoLogo', '-NoProfile', '-Command', command],
                                       text=True, creationflags=subprocess.CREATE_NO_WINDOW)
    process_ids = {process.pid, *(int(value) for value in children.split())}
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise AssertionError(process.communicate())
        found = []

        @CALLBACK
        def visit(hwnd, _):
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value in process_ids and user32.IsWindowVisible(hwnd) and window_class(hwnd) == '#32770':
                found.append(hwnd)
            return True

        user32.EnumWindows(visit, 0)
        if found:
            return found[0]
        time.sleep(0.05)
    raise AssertionError('Окно выбора папки не появилось')


def assert_modern_dialog(hwnd) -> None:
    classes = set()

    @CALLBACK
    def visit(child, _):
        classes.add(window_class(child))
        return True

    user32.EnumChildWindows(hwnd, visit, 0)
    assert 'Breadcrumb Parent' in classes, ('Нет адресной строки', classes)
    assert 'DUIViewWndClassName' in classes, ('Нет списка папок Проводника', classes)
    assert any('Search' in name for name in classes), ('Нет поиска', classes)


def main() -> None:
    python = sys.argv[1] if len(sys.argv) > 1 else sys.executable
    picker = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / 'folder_picker.py'
    scratch = ROOT / '_work'
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='modern-folder-', dir=scratch) as temporary:
        selected = Path(temporary) / "Папка с пробелами $ ` ; '"
        selected.mkdir()
        for button_id in (1, 2):
            process = subprocess.Popen([python, '-B', '-X', 'utf8', str(picker), str(selected)],
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       text=True, encoding='utf-8', creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                hwnd = wait_for_dialog(process)
                assert_modern_dialog(hwnd)
                button = user32.GetDlgItem(hwnd, button_id)
                assert button and user32.PostMessageW(button, 0xF5, 0, 0)
                stdout, stderr = process.communicate(timeout=10)
                assert process.returncode == 0, stderr
                assert stdout == (str(selected) if button_id == 1 else ''), stdout
            finally:
                if process.poll() is None:
                    process.kill()
                process.communicate(timeout=10)
    if not any(scratch.iterdir()):
        scratch.rmdir()
    print('OK: Explorer address bar, search and folder list; selection and cancellation; Unicode paths.')


if __name__ == '__main__':
    main()
