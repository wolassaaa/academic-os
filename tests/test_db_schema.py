import sqlite3

from academic_os import db as db_module
from academic_os.db import SCHEMA, Database


def schema_rows(path):
    with sqlite3.connect(path) as connection:
        return sorted(connection.execute("SELECT type, name, tbl_name, sql FROM sqlite_master").fetchall(), key=repr)


def test_new_database_creates_the_schema_in_one_transaction(tmp_path, monkeypatch):
    original = sqlite3.connect
    statements = []

    def traced(*args, **kwargs):
        connection = original(*args, **kwargs)
        connection.set_trace_callback(lambda sql: statements.append(sql.strip().upper()))
        return connection
    monkeypatch.setattr(db_module.sqlite3, 'connect', traced)
    Database(tmp_path / 'state.sqlite3')
    creates = [index for index, sql in enumerate(statements) if sql.startswith('CREATE')]
    assert len(creates) >= 40
    first, last = creates[0], creates[-1]
    # Autocommit would flush every CREATE to disk separately (about 1.5 s per new database on Windows).
    assert any(sql.startswith('BEGIN') for sql in statements[:first]), statements[:first]
    assert not any(sql.startswith(('COMMIT', 'END', 'ROLLBACK')) for sql in statements[first:last])
    assert any(sql.startswith('COMMIT') for sql in statements[last:])


def test_schema_is_identical_to_statement_by_statement_creation(tmp_path):
    Database(tmp_path / 'new.sqlite3')
    reference = tmp_path / 'reference.sqlite3'
    with sqlite3.connect(reference) as connection:
        connection.execute('PRAGMA journal_mode=WAL')
        connection.executescript(SCHEMA)
        connection.execute("INSERT OR IGNORE INTO meta VALUES('schema_version','1')")
    assert schema_rows(tmp_path / 'new.sqlite3') == schema_rows(reference)
    # Re-opening an existing database is still a no-op.
    Database(tmp_path / 'new.sqlite3')
    assert schema_rows(tmp_path / 'new.sqlite3') == schema_rows(reference)
