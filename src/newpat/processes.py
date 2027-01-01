"""Process options for internal, noninteractive client work."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import subprocess


def background_process_options() -> dict[str, int]:
    """Keep background Windows helpers inside the desktop UI and logs.

    A GUI launched by pythonw has no console to inherit. Without this flag,
    console helpers such as wsl.exe create a separate visible window. Do not
    use these options for the explicit interactive setup/update handoff.
    """
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


@contextmanager
def producer_lease(path: Path):
    """Keep the grant live even if the client dies before Compose creates anything.

    The producer inherits only this extra descriptor. Closing our copy must
    not unlock the child's copy, so this is not a process-local byte lock.
    """
    if os.name == "nt":
        import ctypes
        from newpat.activity import _windows_kernel

        kernel = _windows_kernel()
        # OPEN_ALWAYS, no sharing. The last inherited handle releases the file.
        handle = kernel.CreateFileW(str(path), 0xC0000000, 0, None, 4, 0x80, None)
        if handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            startup = subprocess.STARTUPINFO()
            startup.lpAttributeList = {"handle_list": [handle]}
            os.set_handle_inheritable(handle, True)
            yield {"startupinfo": startup}
        finally:
            kernel.CloseHandle(handle)
    else:
        import fcntl
        with path.open("ab") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield {"pass_fds": (stream.fileno(),)}


def producer_active(path: Path) -> bool:
    """Probe without creating a marker or waiting for the producer."""
    try:
        with path.open("rb") as stream:
            if os.name != "nt":
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except FileNotFoundError:
        return False
    except (BlockingIOError, PermissionError):
        return True
    return False
