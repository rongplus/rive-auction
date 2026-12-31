import pytest

import accounts


def test_local_admin(tmp_path, monkeypatch):
    monkeypatch.setattr(accounts, "DB", tmp_path / "admin.db")
    accounts.init()
    login = dict(email="admin", password="my private gallery password")
    with pytest.raises(ValueError):
        accounts.authenticate(login | {"name": "admin"}, True)
    secret = accounts.create_admin()
    with pytest.raises(ValueError):
        accounts.activate_admin("wrong", login["password"])
    with pytest.raises(ValueError):
        accounts.authenticate(login, False)
    token = accounts.activate_admin(secret, login["password"])
    assert accounts.current(token)["host"]
    with pytest.raises(ValueError):
        accounts.activate_admin(secret, "changed password")
    with pytest.raises(ValueError):
        accounts.create_admin()
    accounts.logout(token)
    assert accounts.current(accounts.authenticate(login, False))["host"]
    ordinary = accounts.authenticate(
        dict(email="someone@example.com", name="admin", password="test1234567"), True
    )
    assert not accounts.current(ordinary)["host"]


def test_account(tmp_path, monkeypatch):
    monkeypatch.setattr(accounts, "DB", tmp_path / "test.db")
    accounts.init()
    data = dict(email="Art@example.com", password="a sample password", name="青松林")
    token = accounts.authenticate(data, True)
    assert accounts.current(token)["name"] == "青松林"
    with pytest.raises(ValueError):
        accounts.authenticate(data, True)
    with pytest.raises(ValueError):
        accounts.authenticate(data | {"password": "wrong"}, False)
    other = accounts.authenticate(data | {"email": "art@example.com"}, False)
    accounts.logout(token)
    assert accounts.current(token) is None
    assert accounts.current(other)["email"] == "art@example.com"
