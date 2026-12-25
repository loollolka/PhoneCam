"""Feeds the OBS Virtual Camera without OBS.

OBS Studio brings a small camera driver. Discord, Zoom or a browser load it, and it shows them
whatever lies in a piece of shared memory with a fixed name. This module creates that memory and
puts pictures into it, so OBS itself does not have to run.

The memory, all numbers little endian:
  header   u32 number of the picture being written, u32 number of the last finished picture,
           u32 state, 3 x u32 where the three slots start, u32 kind (0 = video),
           u32 width, u32 height, u64 time per picture in units of 100 ns at byte 40,
           8 x u32 unused
  slot     starts at a multiple of 32 bytes: 32 bytes that begin with u64 time of the picture in ns,
           then the picture as NV12 (width * height bytes Y, then U and V by turns, half as much)
Picture number n goes to slot n % 3.
"""

import ctypes
import os
import time
import winreg
from ctypes import wintypes
from pathlib import Path

import cv2
import numpy as np

MEMORY_NAME = "OBSVirtualCamVideo"
SLOTS = 3
ALIGN = 32
SLOT_HEAD = 32
STARTING, READY, STOPPING = 1, 2, 3

# U and V from blue, green, red: BT.601, the narrow "TV" range that cameras use
CHROMA = np.array([[0.4392, -0.2910, -0.1482, 128.0],
                   [-0.0714, -0.3678, 0.4392, 128.0]], np.float32)


class CameraBusy(Exception):
    """Another program (OBS itself or a second copy) feeds the virtual camera."""


class Head(ctypes.LittleEndianStructure):
    _fields_ = [("writing", ctypes.c_uint32), ("finished", ctypes.c_uint32), ("state", ctypes.c_uint32),
                ("slots", ctypes.c_uint32 * SLOTS), ("kind", ctypes.c_uint32),
                ("width", ctypes.c_uint32), ("height", ctypes.c_uint32),
                ("period", ctypes.c_uint64), ("unused", ctypes.c_uint32 * 8)]


_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel.CreateFileMappingW.argtypes = (wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                                       wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR)
_kernel.CreateFileMappingW.restype = wintypes.HANDLE
_kernel.MapViewOfFile.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t)
_kernel.MapViewOfFile.restype = ctypes.c_void_p
_kernel.UnmapViewOfFile.argtypes = (ctypes.c_void_p,)
_kernel.CloseHandle.argtypes = (wintypes.HANDLE,)

PAGE_FILE = wintypes.HANDLE(-1)
PAGE_READWRITE = 0x04
MAP_READ_WRITE = 0x02 | 0x04
ERROR_ACCESS_DENIED = 5
ERROR_ALREADY_EXISTS = 183


def to_nv12(bgr: np.ndarray) -> np.ndarray:
    """Turns a BGR picture with even sides into NV12, one array of height * 3 / 2 rows."""
    h, w = bgr.shape[:2]
    out = cv2.cvtColor(bgr, cv2.COLOR_BGR2YUV_I420)
    # OpenCV takes the colour of one pixel out of four, which frays coloured edges: use the average
    small = cv2.resize(bgr, (w // 2, h // 2), interpolation=cv2.INTER_AREA)
    out[h:] = cv2.transform(small, CHROMA).reshape(h // 2, w)
    return out


class VirtualCamera:
    """The writing side of the virtual camera. Exists for one picture size; open a new one to change it."""

    def __init__(self, width: int, height: int, fps: int = 30, name: str = MEMORY_NAME) -> None:
        picture = width * height * 3 // 2
        starts, end = [], ctypes.sizeof(Head)
        for _ in range(SLOTS):
            start = -(-end // ALIGN) * ALIGN
            starts.append(start)
            end = start + SLOT_HEAD + picture

        self._memory = _kernel.CreateFileMappingW(PAGE_FILE, None, PAGE_READWRITE, 0, end, name)
        error = ctypes.get_last_error()
        if not self._memory:
            # Memory of a program that runs as administrator cannot even be opened
            if error == ERROR_ACCESS_DENIED:
                raise CameraBusy(name)
            raise ctypes.WinError(error)
        if error == ERROR_ALREADY_EXISTS:
            _kernel.CloseHandle(self._memory)
            raise CameraBusy(name)
        self._view = _kernel.MapViewOfFile(self._memory, MAP_READ_WRITE, 0, 0, end)
        if not self._view:
            error = ctypes.get_last_error()
            _kernel.CloseHandle(self._memory)
            raise ctypes.WinError(error)

        self._head = Head.from_address(self._view)
        self._times = [ctypes.c_uint64.from_address(self._view + s) for s in starts]
        self._pictures = [np.ctypeslib.as_array((ctypes.c_uint8 * picture).from_address(self._view + s + SLOT_HEAD))
                          for s in starts]
        self._head.slots[:] = starts
        self._head.width, self._head.height = width, height
        self._head.period = 10_000_000 // fps
        self._head.state = STARTING

    def send(self, nv12: np.ndarray) -> None:
        """Shows a picture made by to_nv12."""
        number = (self._head.writing + 1) & 0xFFFFFFFF
        self._head.writing = number
        slot = number % SLOTS
        self._times[slot].value = time.perf_counter_ns()
        self._pictures[slot][:] = nv12.reshape(-1)
        self._head.finished = number
        self._head.state = READY

    def close(self) -> None:
        """Tells the readers that the camera is off and gives the memory back."""
        if not self._view:
            return
        self._head.state = STOPPING
        self._head, self._times, self._pictures = None, [], []
        _kernel.UnmapViewOfFile(self._view)
        _kernel.CloseHandle(self._memory)
        self._view = None


# --- the driver of OBS ---------------------------------------------------------
DRIVER_KEY = r"SOFTWARE\Classes\CLSID\{A3FCE0F5-3493-419F-958A-ABA1250EC20B}\InprocServer32"
VIEWS = {64: winreg.KEY_WOW64_64KEY, 32: winreg.KEY_WOW64_32KEY}


def _machine_value(path: str, bits: int) -> str:
    """The default value of a key in HKEY_LOCAL_MACHINE as 64-bit or 32-bit programs see it."""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, winreg.KEY_READ | VIEWS[bits]) as key:
            return os.path.expandvars(str(winreg.QueryValueEx(key, "")[0])).strip('"')
    except OSError:
        return ""


def _find_files(registered: list[str]) -> dict[int, Path]:
    """Looks for the driver files in the folder of OBS: by its registry key or by the old path of the driver."""
    roots = [Path(p) for p in (_machine_value(r"SOFTWARE\OBS Studio", 64),
                               _machine_value(r"SOFTWARE\OBS Studio", 32)) if p]
    for old in registered:
        roots += [p for p in Path(old).parents if (p / "bin" / "64bit" / "obs64.exe").is_file()]
    for root in roots:
        found = {}
        for bits in VIEWS:
            for file in root.rglob(f"obs-virtualcam-module{bits}.dll"):
                found[bits] = file
                break
        if 64 in found:
            return found
    return {}


def driver_state() -> tuple[str, dict[int, Path]]:
    """Checks whether Windows knows the driver.

    Returns "ok"; "broken" when Windows looks for the driver in a place where it no longer is
    (this happens after an update of OBS), together with the files to register again;
    or "missing" when there is no OBS.
    """
    registered = {bits: _machine_value(DRIVER_KEY, bits) for bits in VIEWS}
    paths = [p for p in registered.values() if p]
    if registered[64] and all(Path(p).is_file() for p in paths):
        return "ok", {}
    files = _find_files(paths)
    return ("broken", files) if files else ("missing", {})


def repair_driver(files: dict[int, Path]) -> bool:
    """Registers the driver again. Windows asks for administrator rights."""
    windir = os.environ.get("SystemRoot", r"C:\Windows")
    parts = [f'"{windir}\\{folder}\\regsvr32.exe" /s "{files[bits]}"'
             for bits, folder in ((64, "System32"), (32, "SysWOW64")) if bits in files]
    # cmd removes the outer pair of quotes, so the whole command gets one more pair
    params = '/c "' + " & ".join(parts) + '"'
    return ctypes.windll.shell32.ShellExecuteW(None, "runas", "cmd.exe", params, None, 0) > 32
