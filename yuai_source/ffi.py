from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

_LIB: ctypes.CDLL | None = None


def _candidate_paths() -> list[str]:
    env_path = os.environ.get("YUAI_LIB_PATH")
    candidates: list[str] = []
    if env_path:
        candidates.append(env_path)
    ext = ".dylib" if sys.platform == "darwin" else (".dll" if os.name == "nt" else ".so")
    prefix = "" if os.name == "nt" else "lib"
    filename = f"{prefix}yuai{ext}"

    here = Path(__file__).resolve()
    for rel in [
        here.parents[2] / "yuai" / "target" / "release" / filename,
        here.parents[2] / "yuai" / "target" / "debug" / filename,
    ]:
        if rel.is_file():
            candidates.append(str(rel))
    candidates.append(filename)
    return candidates


def load_lib() -> ctypes.CDLL:
    global _LIB
    if _LIB is not None:
        return _LIB
    last_err: Exception | None = None
    for path in _candidate_paths():
        try:
            lib = ctypes.CDLL(path)
            _configure_signatures(lib)
            _LIB = lib
            return lib
        except OSError as exc:
            last_err = exc
    raise RuntimeError(f"Could not load libyuai (set YUAI_LIB_PATH): {last_err}")


def _configure_signatures(lib: ctypes.CDLL) -> None:
    c_u8_p = ctypes.POINTER(ctypes.c_uint8)
    c_size_p = ctypes.POINTER(ctypes.c_size_t)
    c_void_p = ctypes.c_void_p
    c_char_p = ctypes.c_char_p

    lib.yuai_compile.argtypes = [c_char_p, ctypes.c_size_t, c_size_p]
    lib.yuai_compile.restype = c_u8_p

    lib.yuai_vm_init_with_target.argtypes = [
        c_char_p,
        ctypes.c_size_t,
        c_char_p,
        c_char_p,
        ctypes.POINTER(c_void_p),
    ]
    lib.yuai_vm_init_with_target.restype = c_void_p

    lib.yuai_vm_restore.argtypes = [c_char_p, ctypes.c_size_t, c_char_p, ctypes.c_size_t]
    lib.yuai_vm_restore.restype = c_void_p

    lib.yuai_vm_dispatch.argtypes = [c_void_p, c_char_p]
    lib.yuai_vm_dispatch.restype = c_void_p

    lib.yuai_vm_set_target.argtypes = [c_void_p, c_char_p]
    lib.yuai_vm_set_target.restype = c_void_p

    lib.yuai_vm_tree_json.argtypes = [c_void_p]
    lib.yuai_vm_tree_json.restype = c_void_p

    lib.yuai_vm_stats_json.argtypes = [c_void_p]
    lib.yuai_vm_stats_json.restype = c_void_p

    lib.yuai_vm_snapshot.argtypes = [c_void_p, c_size_p]
    lib.yuai_vm_snapshot.restype = c_u8_p

    lib.yuai_vm_free.argtypes = [c_void_p]
    lib.yuai_vm_free.restype = None

    lib.yuai_snapshot_sign.argtypes = [c_char_p, ctypes.c_size_t, c_char_p, ctypes.c_size_t, c_size_p]
    lib.yuai_snapshot_sign.restype = c_u8_p

    lib.yuai_snapshot_verify.argtypes = [c_char_p, ctypes.c_size_t, c_char_p, ctypes.c_size_t, c_size_p]
    lib.yuai_snapshot_verify.restype = c_u8_p

    lib.yuai_string_free.argtypes = [c_void_p]
    lib.yuai_string_free.restype = None

    lib.yuai_bytes_free.argtypes = [c_u8_p, ctypes.c_size_t]
    lib.yuai_bytes_free.restype = None


def take_c_string(lib: ctypes.CDLL, ptr: int | None) -> str | None:
    if not ptr:
        return None
    try:
        raw = ctypes.cast(ptr, ctypes.c_char_p).value
        return raw.decode("utf-8") if raw is not None else None
    finally:
        lib.yuai_string_free(ptr)


def take_c_bytes(lib: ctypes.CDLL, ptr: ctypes.POINTER(ctypes.c_uint8), length: int) -> bytes:
    if not ptr:
        return b""
    try:
        return ctypes.string_at(ptr, length)
    finally:
        lib.yuai_bytes_free(ptr, length)
