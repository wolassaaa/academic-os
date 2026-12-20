"""One process owns both loopback applications and the durable worker."""
from __future__ import annotations

import logging
import json
import os
import secrets
import queue
import socket
import threading
import time
from pathlib import Path

import uvicorn

from .api import create_app
from .worker import Worker

log = logging.getLogger(__name__)
_unfinished_runtimes = []


class InstanceLock:
    """OS lock survives stale lock files and is released by process termination."""
    def __init__(self, data_dir):
        self.path = Path(data_dir) / 'runtime.lock'
        self.file = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = self.path.open('a+b')
        self.file.seek(0, 2)
        if self.file.tell() == 0:
            self.file.write(b'0')
            self.file.flush()
        self.file.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.file.close()
            self.file = None
            raise RuntimeError('Academic OS is already running or being maintained for this data directory') from exc
        return self

    def __exit__(self, *args):
        if self.file:
            self.file.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_UN)
            self.file.close()
            self.file = None


PORT_TAKEN = {13, 48, 98, 10048, 10013}


class Runtime:
    def __init__(self, core, config_path=None, allow_port_fallback=False):
        self.core, self.config_path = core, config_path
        self.lock = InstanceLock(core.settings.data_dir)
        self.servers = []
        self.threads = []
        self.allow_port_fallback = allow_port_fallback
        # Actual loopback ports of this run (None: not started). config.json is never rewritten.
        self.ports = {}
        # Desktop launcher only: configured port of an optional service that was taken, so it did not start.
        self.unavailable = {}
        self.ready = threading.Event()

    def run(self, stop: threading.Event, startup_timeout=20, on_ready=None):
        self.lock.__enter__()
        opened = []
        sockets = {}
        errors = queue.Queue()
        settings = self.core.settings
        try:
            # Bind every port before starting the worker or accepting requests. Fixed ports go
            # first, so a fallback management port can never take one of them.
            wanted = {'dashboard_port': settings.dashboard_port}
            if settings.agent_gateway_port:
                wanted['agent_gateway_port'] = settings.agent_gateway_port
            wanted['port'] = settings.port
            for attribute, port in wanted.items():
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                opened.append(sock)
                if os.name == 'nt':
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                try:
                    sock.bind(('127.0.0.1', port))
                except OSError as exc:
                    if not self.allow_port_fallback or (getattr(exc, 'winerror', None) or exc.errno) not in PORT_TAKEN:
                        exc.aos_port = port
                        raise
                    if attribute != 'port':
                        # Remote viewers and agents reach these through a fixed forward (tailscale serve):
                        # never move them silently; start without the service and say so.
                        log.warning('%s %s is taken; starting without it', attribute, port)
                        self.unavailable[attribute] = port
                        continue
                    # Only the local workbench may move, for this run only.
                    sock.bind(('127.0.0.1', 0))
                sock.listen(128)
                sock.setblocking(False)
                sockets[attribute] = sock
            order = ['port', *(attribute for attribute in wanted if attribute != 'port')]
            self.ports = {attribute: sockets[attribute].getsockname()[1] if attribute in sockets else None for attribute in order}
            # In-process users of the local address (Google sign-in redirect) read it from here.
            self.core.runtime_ports = dict(self.ports)
            self.core._instance_nonce = secrets.token_urlsafe(32)
            metadata = settings.data_dir / 'runtime.json'
            temporary = metadata.with_suffix('.tmp')
            temporary.write_text(json.dumps({'pid': os.getpid(), **self.ports, 'nonce': self.core._instance_nonce}), encoding='utf-8')
            os.replace(temporary, metadata)
            def supervise(name, target):
                try:
                    target()
                    if not stop.is_set():
                        errors.put(RuntimeError(f'{name} stopped unexpectedly'))
                except BaseException as exc:
                    errors.put(RuntimeError(f'{name} failed: {type(exc).__name__}'))
                    log.error('%s failed (%s)', name, type(exc).__name__)
                finally:
                    stop.set()
            apps = [('management', 'port', create_app(self.core, remote=False, config_path=self.config_path))]
            if 'dashboard_port' in sockets:
                apps.append(('dashboard', 'dashboard_port', create_app(self.core, remote=True, config_path=self.config_path)))
            if 'agent_gateway_port' in sockets:
                from .mcp import create_gateway_app
                apps.append(('agent-gateway', 'agent_gateway_port', create_gateway_app(f"http://127.0.0.1:{self.ports['port']}")))
            for name, attribute, app in apps:
                sock = sockets[attribute]
                server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', log_level='warning', access_log=False, proxy_headers=False, timeout_graceful_shutdown=20))
                self.servers.append(server)
                thread = threading.Thread(target=supervise, args=(name, lambda server=server, sock=sock: server.run(sockets=[sock])), name='aos-' + name)
                self.threads.append(thread)
                thread.start()
            deadline = time.monotonic() + startup_timeout
            while not all(server.started for server in self.servers):
                if stop.wait(.05):
                    raise errors.get_nowait() if not errors.empty() else RuntimeError('Startup interrupted')
                if time.monotonic() > deadline:
                    raise RuntimeError('HTTP server startup timed out')
            # This process holds the instance lock, so a lease left by a hard kill or reboot is taken over.
            worker = Worker(self.core, take_over_lease=True)
            thread = threading.Thread(target=supervise, args=('worker', lambda: worker.run(stop)), name='aos-worker')
            self.threads.append(thread)
            thread.start()
            self.ready.set()
            if on_ready:
                try:
                    on_ready(self)
                except Exception as exc:  # noqa: BLE001 - announcing addresses must not stop the backend
                    log.warning('could not announce the running addresses (%s)', type(exc).__name__)
            while not stop.wait(.2):
                pass
        finally:
            stop.set()
            for server in self.servers:
                server.should_exit = True
            for thread in self.threads:
                thread.join(timeout=60)
            for sock in opened:
                sock.close()
            if any(thread.is_alive() for thread in self.threads):
                # Keep the process lock while unfinished work still has access to state.
                _unfinished_runtimes.append(self)
                raise RuntimeError('Shutdown exceeded 60 seconds; process still owns the instance lock')
            (settings.data_dir / 'runtime.json').unlink(missing_ok=True)
            self.lock.__exit__()
        # Checked only after every thread has ended: the worker sets stop before its error is
        # queued, so an earlier check could report a dead backend as a clean stop (exit code 0).
        if not errors.empty():
            raise errors.get_nowait()
