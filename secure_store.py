"""Small Windows DPAPI-backed secret store for local credentials."""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes
from pathlib import Path


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _input_blob(data: bytes) -> tuple[_DataBlob, ctypes.Array[ctypes.c_char]]:
    buffer = ctypes.create_string_buffer(data)
    return _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))), buffer


def _crypt(data: bytes, *, decrypt: bool) -> bytes:
    if os.name != "nt":
        raise OSError("Secure credential storage requires Windows")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    input_blob, input_buffer = _input_blob(data)
    output_blob = _DataBlob()
    flags = 0x1  # CRYPTPROTECT_UI_FORBIDDEN
    if decrypt:
        operation = crypt32.CryptUnprotectData
        arguments = (ctypes.byref(input_blob), None, None, None, None, flags, ctypes.byref(output_blob))
    else:
        operation = crypt32.CryptProtectData
        arguments = (ctypes.byref(input_blob), "PD3 Mod Manager Nexus key", None, None, None, flags, ctypes.byref(output_blob))
    operation.restype = wintypes.BOOL
    if not operation(*arguments):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(output_blob.pbData, output_blob.cbData)
    finally:
        kernel32.LocalFree(output_blob.pbData)
        del input_buffer


def save_secret(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encrypted = _crypt(value.encode("utf-8"), decrypt=False)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_bytes(encrypted)
    temporary.replace(path)


def load_secret(path: Path) -> str:
    try:
        return _crypt(path.read_bytes(), decrypt=True).decode("utf-8")
    except (OSError, UnicodeError):
        return ""


def delete_secret(path: Path) -> None:
    path.unlink(missing_ok=True)
