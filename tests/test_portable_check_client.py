import json

import pytest

from academic_os.portable_check import diagnose_oauth_client


class Store:
    def __init__(self, values=None):
        self.values = dict(values or {})

    def get(self, name):
        if name not in self.values:
            raise RuntimeError('missing')
        return self.values[name]


class Connection:
    def __init__(self, store):
        self.store = store

    def summary(self):
        return {'google_client_configured': 'google-oauth-client' in self.store.values}


def test_bundled_client_is_loaded_into_fresh_store(tmp_path):
    bundled = tmp_path / 'oauth-client.json'
    bundled.write_text('{}', encoding='utf-8')
    store = Store({'google-oauth-client': json.dumps({'client_id': 'id', 'client_secret': 'secret'})})
    assert diagnose_oauth_client(Connection(store), store, bundled) == ['fresh_credential_store_bundled_client']


def test_bundled_client_missing_from_store_fails(tmp_path):
    bundled = tmp_path / 'oauth-client.json'
    bundled.write_text('{}', encoding='utf-8')
    store = Store()
    with pytest.raises(AssertionError):
        diagnose_oauth_client(Connection(store), store, bundled)


def test_self_hosted_package_ships_no_client(tmp_path):
    store = Store()
    assert diagnose_oauth_client(Connection(store), store, tmp_path / 'oauth-client.json') == ['self_hosted_no_bundled_client']


def test_self_hosted_package_with_stray_client_fails(tmp_path):
    store = Store({'google-oauth-client': '{}'})

    class Unconfigured(Connection):
        def summary(self):
            return {'google_client_configured': False}

    with pytest.raises(AssertionError):
        diagnose_oauth_client(Unconfigured(store), store, tmp_path / 'oauth-client.json')
    with pytest.raises(AssertionError):
        diagnose_oauth_client(Connection(store), store, tmp_path / 'oauth-client.json')
