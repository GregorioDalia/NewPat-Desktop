"""Coordinate scientific child processes, thread limits and diagnostics."""

from contextlib import contextmanager
import os
from pathlib import Path
import select
import signal
import threading
import time


THREAD_LIMITS = {
    name: "1" for name in (
        "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS", "BLIS_NUM_THREADS",
        "VROOM_THREADS",
    )
}


@contextmanager
def execution_environment(work_dir: Path | None = None):
    """Keep each step's effective worker decisions in its own writable directory.

    Mixed plans execute steps in order. Independent SNP batches isolate samples
    in separate workers whose R pools stay serial; other steps may use the shared
    bounded R pool. Threaded libraries must not multiply the process budget.
    """
    # Native R invocation has no managed work directory but must respect the
    # same thread budget as validated requests and workflow plans.
    directory = None
    values = THREAD_LIMITS.copy()
    if work_dir is not None:
        directory = Path(work_dir) / "parallel"
        if directory.is_symlink():
            raise ValueError("Parallel diagnostics directory cannot be a symbolic link")
        directory.mkdir(parents=True, exist_ok=True)
        values["NEWPAT_PARALLEL_LOG_DIR"] = str(directory)
    previous = {name: os.environ.get(name) for name in values}
    try:
        os.environ.update(values)
        yield directory
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def wait_for_pool_change(processes):
    """Wake on the first child exit or the next 50 ms supervision tick.

    The caller still polls every child and owns all reaping, error handling
    and cancellation. Never wait for just the first job in submission order.
    """
    if hasattr(os, "pidfd_open") and hasattr(select, "poll"):
        descriptors = []
        try:
            watcher = select.poll()
            for process in processes:
                if process.returncode is not None:
                    return
                descriptor = os.pidfd_open(process.pid)
                descriptors.append(descriptor)
                watcher.register(descriptor, select.POLLIN)
            if descriptors:
                watcher.poll(50)
            return
        except OSError:
            # pidfds may be disabled by the runtime or temporarily unavailable.
            pass
        finally:
            # Release even a partially registered set before launching more work.
            for descriptor in descriptors:
                os.close(descriptor)
    time.sleep(0.05)


class Cancelled(KeyboardInterrupt):
    def __init__(self, signum):
        self.signum = signum
        super().__init__(f"Scientific execution cancelled by signal {signum}")


class Cancellation:
    """One stop request per supervisor. Keep the first signal as the exit reason."""

    def __init__(self):
        self.signum = None

    def receive(self, signum, _frame):
        if self.signum is None:
            self.signum = signum

    def requested(self):
        return self.signum is not None

    def check(self):
        if self.requested():
            raise Cancelled(self.signum)

    @property
    def exit_code(self):
        return 128 + (self.signum or signal.SIGINT)


@contextmanager
def cancellation_handlers(cancellation=None):
    """Keep handlers installed through publication and restore them on every exit."""
    if cancellation is None:
        cancellation = Cancellation()
    previous = {}
    try:
        if threading.current_thread() is threading.main_thread():
            for signum in (signal.SIGINT, signal.SIGTERM):
                previous[signum] = signal.signal(signum, cancellation.receive)
        yield cancellation
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)
