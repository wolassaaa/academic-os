import logging
import threading
import time

from academic_os import exports
from academic_os.config import Settings
from academic_os.core import Core
from academic_os.db import Database
from academic_os.worker import Worker


def stale_lease(core, owner='worker-killed'):
    # What a hard kill or reboot leaves behind: a lease that is still valid for lease_seconds.
    with core.db.transaction() as db:
        db.execute("INSERT INTO locks VALUES('active-worker',?,?)", (owner, time.time() + core.settings.lease_seconds))


def lease_owner(core):
    with core.db.connect() as db:
        row = db.execute("SELECT owner FROM locks WHERE name='active-worker'").fetchone()
    return row[0] if row else None


def test_instance_lock_holder_takes_over_an_unexpired_foreign_lease(tmp_path):
    settings = Settings(data_dir=tmp_path)
    core = Core(Database(settings.database_path), settings)
    stale_lease(core)
    job = core.enqueue('example', {}, 'interrupted-by-the-kill')['id']
    with core.db.transaction() as db:
        db.execute("UPDATE jobs SET status='running',lease_token='worker-killed:lease_1',lease_until=? WHERE id=?", (time.time() + settings.lease_seconds, job))
    # Without the per-data-directory instance lock the lease still protects the other owner.
    assert not Worker(core, handlers={}).acquire()
    assert lease_owner(core) == 'worker-killed'
    runtime_worker = Worker(core, handlers={'example': lambda payload: {'ok': True}}, take_over_lease=True)
    assert runtime_worker.acquire()
    assert lease_owner(core) == runtime_worker.owner
    assert runtime_worker.heartbeat()
    # The dead worker's job is retried now, not after its own 20-minute lease.
    claimed = runtime_worker.claim()
    assert claimed and claimed['id'] == job
    runtime_worker.execute(claimed)
    assert core.list_jobs()[0]['status'] == 'done'


def test_worker_run_with_takeover_starts_despite_a_stale_lease(tmp_path):
    settings = Settings(data_dir=tmp_path)
    core = Core(Database(settings.database_path), settings)
    stale_lease(core)
    worker = Worker(core, handlers={}, take_over_lease=True)
    stop, failures = threading.Event(), []

    def run():
        try:
            worker.run(stop)
        except BaseException as exc:  # noqa: BLE001 - surfaced through the assertion
            failures.append(exc)
    thread = threading.Thread(target=run)
    thread.start()
    try:
        until = time.monotonic() + 10
        while core.db.get_meta('heartbeat') is None:
            assert not failures, failures
            assert time.monotonic() < until, 'worker never beat'
            time.sleep(.05)
        assert lease_owner(core) == worker.owner
    finally:
        stop.set()
        thread.join(15)
    assert not thread.is_alive() and not failures
    assert lease_owner(core) is None


def failing_replace(monkeypatch, times):
    original = exports.os.replace
    calls = []

    def replace(source, target):
        calls.append(target)
        if times is None or len(calls) <= times:
            raise PermissionError(13, 'synthetic: latest.md is open in another program')
        return original(source, target)
    monkeypatch.setattr(exports.os, 'replace', replace)
    return calls


def test_periodic_export_failure_is_logged_and_retried_next_round(tmp_path, monkeypatch, caplog):
    settings = Settings(data_dir=tmp_path)
    core = Core(Database(settings.database_path), settings)
    calls = failing_replace(monkeypatch, times=1)
    worker = Worker(core, handlers={})
    target = tmp_path / 'exports' / 'latest.md'
    with caplog.at_level(logging.WARNING, logger='academic_os.worker'):
        assert worker.export_periodic(now=1000) is None
    assert len(calls) == 1 and not target.exists()
    assert any('export' in record.getMessage() and 'PermissionError' in record.getMessage() for record in caplog.records)
    assert not list(target.parent.glob('*.tmp'))
    assert worker.export_periodic(now=1030) is None and len(calls) == 1
    assert worker.export_periodic(now=1060) == target
    assert target.exists() and len(calls) == 2


def test_locked_export_file_does_not_stop_the_worker(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path)
    core = Core(Database(settings.database_path), settings)
    calls = failing_replace(monkeypatch, times=None)
    worker = Worker(core, handlers={})
    stop, failures = threading.Event(), []

    def run():
        try:
            worker.run(stop)
        except BaseException as exc:  # noqa: BLE001 - surfaced through the assertion
            failures.append(exc)
    thread = threading.Thread(target=run)
    thread.start()
    try:
        until = time.monotonic() + 10
        while not calls:
            assert time.monotonic() < until, 'export was never attempted'
            time.sleep(.05)
        time.sleep(.5)
        assert thread.is_alive() and not stop.is_set(), failures
    finally:
        stop.set()
        thread.join(15)
    assert not thread.is_alive() and not failures


def test_a_moodle_read_cancelled_by_a_service_stop_is_not_a_failed_read(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path, secure_cookies=False, moodle={'enabled': True})
    core = Core(Database(settings.database_path), settings)
    core.ingest('moodle', [])
    core.stop_event = threading.Event()

    def stopped_mid_read(core):
        core.stop_event.set()
        raise RuntimeError('moodle_collection_cancelled')

    monkeypatch.setattr('academic_os.worker.collect_moodle', stopped_mid_read)
    try:
        Worker(core, handlers={}).collect({}, [], [])
    except RuntimeError:
        pass
    row = next(s for s in core.health()['sources'] if s['id'] == 'moodle')
    assert row['status'] == 'ok' and row['error'] is None
