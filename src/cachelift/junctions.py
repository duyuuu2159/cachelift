from __future__ import annotations

import ctypes
import os
import struct
from pathlib import Path

IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003
FSCTL_SET_REPARSE_POINT = 0x000900A4
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


def is_junction(path: Path) -> bool:
    """Return true for a Windows directory junction (not an ordinary directory)."""
    if os.name != "nt":
        return False
    checker = getattr(path, "is_junction", None)
    if checker is not None:
        return bool(checker())
    try:
        return bool(path.lstat().st_file_attributes & 0x400)
    except (OSError, AttributeError):
        return False


def junction_target(path: Path) -> Path:
    if not is_junction(path):
        raise ValueError(f"not a directory junction: {path}")
    raw = os.readlink(path)
    if raw.startswith("\\\\?\\"):
        raw = raw[4:]
    return Path(os.path.abspath(raw)).resolve(strict=True)


def create_junction(link: Path, target: Path) -> None:
    """Create an NTFS mount-point junction using the native reparse-point API.

    The caller must ensure `link` does not exist and `target` is a real directory.
    This avoids cmd.exe quoting and does not require the symlink privilege.
    """
    if os.name != "nt":
        raise OSError("CacheLift relocation requires Windows directory junctions")
    if link.exists() or link.is_symlink():
        raise FileExistsError(link)
    target = target.resolve(strict=True)
    if not target.is_dir() or is_junction(target):
        raise ValueError(f"junction target must be a real directory: {target}")

    # The substitute name is the NT namespace path; print name is for display.
    print_name = str(target).rstrip("\\")
    if len(print_name) < 3 or print_name[1:3] != ":\\":
        raise ValueError("junction target must be on a local drive")
    substitute_name = "\\??\\" + print_name
    sub = substitute_name.encode("utf-16-le")
    prn = print_name.encode("utf-16-le")
    path_buffer = sub + b"\x00\x00" + prn + b"\x00\x00"
    data_length = 8 + len(path_buffer)
    if data_length > 0x3FFF:
        raise ValueError("junction target path is too long")
    header = struct.pack(
        "<IHHHHHH",
        IO_REPARSE_TAG_MOUNT_POINT,
        data_length,
        0,
        0,
        len(sub),
        len(sub) + 2,
        len(prn),
    )
    payload = header + path_buffer
    buffer = ctypes.create_string_buffer(payload)
    returned = ctypes.c_ulong(0)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = [ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_ulong,
                            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong,
                            ctypes.c_void_p]
    create_file.restype = ctypes.c_void_p
    device_io = kernel32.DeviceIoControl
    device_io.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p,
                          ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong,
                          ctypes.POINTER(ctypes.c_ulong), ctypes.c_void_p]
    device_io.restype = ctypes.c_int
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [ctypes.c_void_p]
    close_handle.restype = ctypes.c_int

    link.mkdir()
    handle = create_file(str(link), GENERIC_WRITE, 0, None, OPEN_EXISTING,
                         FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_BACKUP_SEMANTICS,
                         None)
    if handle == INVALID_HANDLE_VALUE:
        error = ctypes.get_last_error()
        os.rmdir(link)
        raise ctypes.WinError(error)
    try:
        ok = device_io(handle, FSCTL_SET_REPARSE_POINT, buffer, len(payload),
                       None, 0, ctypes.byref(returned), None)
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())
    except Exception:
        os.rmdir(link)
        raise
    finally:
        close_handle(handle)


def remove_junction(link: Path) -> None:
    """Remove the junction directory entry only; never traverse its target."""
    if not is_junction(link):
        raise ValueError(f"refusing to remove a non-junction path: {link}")
    os.rmdir(link)
