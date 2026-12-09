"""Современный диалог выбора папки Windows. Запускается отдельным процессом."""

import ctypes
from ctypes import POINTER, byref, c_long, c_uint32, c_void_p, c_wchar_p
import sys
from uuid import UUID


class GUID(ctypes.Structure):
    _fields_ = [('data1', c_uint32), ('data2', ctypes.c_uint16),
                ('data3', ctypes.c_uint16), ('data4', ctypes.c_ubyte * 8)]


CLSID_FILE_OPEN_DIALOG = GUID.from_buffer_copy(UUID('dc1c5a9c-e88a-4dde-a5a1-60f82a20aef7').bytes_le)
IID_FILE_OPEN_DIALOG = GUID.from_buffer_copy(UUID('d57c7288-d4ad-4768-be02-9d969532d960').bytes_le)
IID_SHELL_ITEM = GUID.from_buffer_copy(UUID('43826d1e-e718-42ee-bc55-a1e261c37bfe').bytes_le)
FOS_PICKFOLDERS = 0x20
FOS_FORCEFILESYSTEM = 0x40
SIGDN_FILESYSPATH = 0x80058000
ERROR_CANCELLED = 0x800704C7


def _call(interface: c_void_p, index: int, argtypes: tuple, *args) -> int:
    """Вызвать метод COM по порядку из Windows SDK (shobjidl_core.h)."""
    vtable = ctypes.cast(interface, POINTER(POINTER(c_void_p))).contents
    method = ctypes.WINFUNCTYPE(c_long, c_void_p, *argtypes)(vtable[index])
    return method(interface, *args)


def _check(result: int) -> None:
    if result < 0:
        raise ctypes.WinError(result)


def choose_folder(initial_folder: str) -> str | None:
    ole32 = ctypes.WinDLL('ole32')
    shell32 = ctypes.WinDLL('shell32')
    ole32.CoInitializeEx.argtypes = [c_void_p, c_uint32]
    ole32.CoInitializeEx.restype = c_long
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    ole32.CoCreateInstance.argtypes = [POINTER(GUID), c_void_p, c_uint32,
                                      POINTER(GUID), POINTER(c_void_p)]
    ole32.CoCreateInstance.restype = c_long
    ole32.CoTaskMemFree.argtypes = [c_void_p]
    ole32.CoTaskMemFree.restype = None
    shell32.SHCreateItemFromParsingName.argtypes = [c_wchar_p, c_void_p,
                                                   POINTER(GUID), POINTER(c_void_p)]
    shell32.SHCreateItemFromParsingName.restype = c_long

    # COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE; this process owns the dialog.
    _check(ole32.CoInitializeEx(None, 0x2 | 0x4))
    dialog, initial, selected, name = (c_void_p() for _ in range(4))
    try:
        _check(ole32.CoCreateInstance(byref(CLSID_FILE_OPEN_DIALOG), None, 1,
                                     byref(IID_FILE_OPEN_DIALOG), byref(dialog)))
        options = c_uint32()
        _check(_call(dialog, 10, (POINTER(c_uint32),), byref(options)))  # GetOptions
        _check(_call(dialog, 9, (c_uint32,),
                     options.value | FOS_PICKFOLDERS | FOS_FORCEFILESYSTEM))  # SetOptions
        _check(shell32.SHCreateItemFromParsingName(initial_folder, None,
                                                   byref(IID_SHELL_ITEM), byref(initial)))
        _check(_call(dialog, 12, (c_void_p,), initial))  # SetFolder
        _check(_call(dialog, 17, (c_wchar_p,), 'Выберите папку для сохранения'))  # SetTitle
        _check(_call(dialog, 18, (c_wchar_p,), 'Выбрать папку'))  # SetOkButtonLabel
        result = _call(dialog, 3, (c_void_p,), None)  # Show
        if result & 0xFFFFFFFF == ERROR_CANCELLED:
            return None
        _check(result)
        _check(_call(dialog, 20, (POINTER(c_void_p),), byref(selected)))  # GetResult
        _check(_call(selected, 5, (c_uint32, POINTER(c_void_p)),
                     SIGDN_FILESYSPATH, byref(name)))  # IShellItem.GetDisplayName
        return ctypes.wstring_at(name)
    finally:
        if name:
            ole32.CoTaskMemFree(name)
        for interface in (selected, initial, dialog):
            if interface:
                _call(interface, 2, ())  # IUnknown.Release
        ole32.CoUninitialize()


if __name__ == '__main__':
    folder = choose_folder(sys.argv[1])
    if folder is not None:
        sys.stdout.write(folder)
