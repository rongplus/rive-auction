import pytest

import accounts
import auction as a


@pytest.fixture
def sale(tmp_path, monkeypatch):
    monkeypatch.setattr(accounts, "DB", tmp_path / "sale.db")
    monkeypatch.setenv("RIVE_TEST", "1")
    accounts.init()
    a.init()
    clock = [1000]
    monkeypatch.setattr(a, "now", lambda: clock[0])
    users = [dict(email=n + "@example.org", name=n) for n in ("host", "one", "two")]

    def run(op, user=0, **data):
        return a.run(users[user] if user is not None else None, op, data)

    users[0]["host"] = True
    for i in (1, 2):
        run("bind", i, method="ok", consent=True)
    for name in ("A", "B", "C"):
        run(
            "save", name=name, artist="林", width=45, height=60, price=101, step=5, images=["DT1945.jpg"]
        )
    run("prepare", items=[1, 2, 3], duration=5, title="专场")
    run("start")
    return run, clock
