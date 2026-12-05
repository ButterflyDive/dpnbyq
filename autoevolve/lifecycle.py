# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Console signals and bounded shutdown for the AutoEvolve service threads."""
from __future__ import annotations

import os
import signal
import threading
import time


class ConsoleShutdown:
    def __init__(self, timeout: float = 8):
        self.timeout = timeout
        self.requested = False
        self._handlers = {}
        self._console_mode = None
        self.watchdog = None
        self.exit_code = 0
        self._watchdog_cancel = threading.Event()

    def handle_signal(self, signum, frame):
        # A signal handler must not wait on logging, state or application locks.
        if self.requested:
            os._exit(130)
        self.requested = True

    def install(self):
        for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
            signum = getattr(signal, name, None)
            if signum is not None:
                self._handlers[signum] = signal.signal(signum, self.handle_signal)
        self._disable_quick_edit()
        self.start_watchdog(0)

    def restore(self):
        for signum, handler in self._handlers.items():
            signal.signal(signum, handler)
        if self._console_mode is not None:
            import ctypes
            handle, mode = self._console_mode
            ctypes.windll.kernel32.SetConsoleMode(handle, mode)

    def _disable_quick_edit(self):
        if os.name != "nt":
            return
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.windll.kernel32
        kernel.GetStdHandle.argtypes = [wintypes.DWORD]
        kernel.GetStdHandle.restype = wintypes.HANDLE
        kernel.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        handle = kernel.GetStdHandle(-10 & 0xFFFFFFFF)
        mode = wintypes.DWORD()
        if kernel.GetConsoleMode(handle, ctypes.byref(mode)):
            if kernel.SetConsoleMode(handle, (mode.value | 0x0080) & ~0x0040):
                self._console_mode = (handle, mode.value)

    def start_watchdog(self, exit_code: int):
        self.exit_code = exit_code
        if self.watchdog is not None:
            return

        def watch():
            while not self.requested:
                if self._watchdog_cancel.wait(0.05):
                    return
            if not self._watchdog_cancel.wait(self.timeout):
                os._exit(self.exit_code)

        # Remains armed through interpreter cleanup and logging atexit callbacks.
        self.watchdog = threading.Thread(target=watch, daemon=True, name="shutdown-deadline")
        self.watchdog.start()

    def cancel_watchdog(self):
        """Used by an embedding caller after shutdown, including lifecycle tests."""
        self._watchdog_cancel.set()


def run_services(server, orchestrator, monitor, poll: int, shutdown: ConsoleShutdown, on_stopping=None):
    """Keep the main thread responsive even if a service is blocked in native I/O."""
    errors = []

    def run_service(function, *args):
        try:
            function(*args)
        except BaseException as exc:
            errors.append(exc)
        finally:
            if not shutdown.requested:
                shutdown.requested = True

    workers = [
        threading.Thread(target=run_service, args=(monitor.run,), daemon=True, name="ft-health-monitor"),
        threading.Thread(target=run_service, args=(orchestrator.run, poll), daemon=True, name="orchestrator"),
        threading.Thread(target=run_service, args=(server.run,), daemon=True, name="dashboard-server"),
    ]
    for worker in workers:
        if shutdown.requested:
            break
        worker.start()
    while not shutdown.requested:
        time.sleep(0.05)

    exit_code = 1 if errors else 0
    shutdown.start_watchdog(exit_code)
    deadline = time.monotonic() + shutdown.timeout
    server.should_exit = True

    def stop_services():
        monitor.stop()
        orchestrator.stop()
        if on_stopping is not None:
            on_stopping()

    stopper = threading.Thread(target=stop_services, daemon=True, name="shutdown-services")
    stopper.start()
    # Never acquire a worker's application locks from the console thread.
    def workers_alive():
        control = getattr(orchestrator, "_control_thread", None)
        return (any(worker.is_alive() for worker in workers)
                or isinstance(control, threading.Thread) and control.is_alive())

    while stopper.is_alive() or workers_alive():
        if time.monotonic() >= deadline:
            os._exit(exit_code)
        time.sleep(0.05)
    if errors:
        raise RuntimeError("An AutoEvolve service stopped unexpectedly") from errors[0]
