import concurrent.futures

import pytest

import accounts
import auction as a
import reminders


def test_host_multi_tab(tmp_path, monkeypatch):
    monkeypatch.setattr(accounts, "DB", tmp_path / "admin.db")
    accounts.init()
    a.init()
    host = dict(email="host", host=True)

    def run(op, **data):
        return a.run(host, op, data)

    run("save", name="A", artist="Art", width=10, height=30, price=100, step=10, images=[a.IMAGES[0]])
    draft = run("prepare", items=[1], duration=3, title="preview")
    new = run("prepare", items=[1], duration=5, title="new", version=draft["version"])
    with pytest.raises(ValueError):
        run("prepare", items=[], duration=5, title="stale", version=draft["version"])
    with pytest.raises(ValueError):
        run("withdraw", version=draft["version"])
    assert run("read")["version"] == new["version"]
    assert run("withdraw", version=new["version"])["stage"] == "draft"


def test_close_versus_bid(sale):
    run, _ = sale
    version = run("read")["version"]

    def compete(is_bid):
        try:
            if is_bid:
                run("bid", 1, lot=1, amount=101, request="at-stop")
            else:
                run("stop", version=version)
        except ValueError as e:
            return str(e)
        return "accepted"

    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        result = list(pool.map(compete, [True, False]))
    assert result.count("accepted") == 1
    state = run("read")
    assert bool(state["lots"][0]["bids"]) == (result[0] == "accepted")
    if state["stage"] == "live":
        run("stop", version=state["version"])
    assert len(run("read")["orders"]) == int(result[0] == "accepted")


def test_expired_duplicate_and_tamper(sale):
    run, clock = sale
    run("bid", 1, lot=1, amount=101, request="double")
    clock[0] = 1301
    assert run("bid", 1, lot=1, amount=101, request="double")["stage"] == "ended"
    with pytest.raises(ValueError):
        run("bid", 1, lot=1, amount=102, request="double")
    with pytest.raises(ValueError):
        run("bid", 1, lot=2, amount=101, request="double")
    assert len(run("read", 1)["orders"]) == 1


def test_last_seconds(sale):
    run, clock = sale
    for i in range(18):
        clock[0] += 145 if i == 0 else 175
        stamp = clock[0]
        state = run("bid", 1 + i % 2, lot=1, amount=101 + 5 * i, request="test" + str(i))
        assert state["lots"][0]["end"] == stamp + 180
    version = state["version"]
    run("bid", 1, lot=1, amount=200, request="final")
    with pytest.raises(ValueError):
        run("stop", version=version)
    clock[0] += 180
    assert run("read", 1)["orders"][0]["amount"] == 20000


def test_sync_revision_and_user(sale):
    run, clock = sale
    first = run("read", 1)
    revision = first["revision"]
    assert run("read", 1, since=revision)["unchanged"]
    assert "unchanged" not in run("read", 2, since=revision)
    run("bid", 1, lot=1, amount=101, request="a")
    refresh = run("read", 1, since=revision)
    assert refresh["revision"] != revision
    clock[0] = 1300
    assert run("read", 1, since=refresh["revision"])["stage"] == "ended"


def test_host_cannot_bid(sale):
    run, _ = sale
    with pytest.raises(ValueError):
        run("bind", 0, method="ok", consent=True)


def test_checkout_concurrency(sale):
    run, clock = sale
    run("bid", 1, lot=1, amount=101, request="a")
    clock[0] = 1300
    run("ready", lot=1, place="画廊", window="上午")
    code = run("read", 1)["orders"][0]["delivery"]["code"]

    def attempt(op):
        try:
            run(op, int(op == "cancel"), lot=1, acknowledged=True, code=code)
            return 1
        except ValueError:
            return 0

    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(attempt, ["cancel", "pickup"])) == 1
    assert len(run("read", 1)["orders"][0]["events"]) == 3


def test_privacy_and_dispute(sale):
    run, clock = sale
    run("bid", 1, lot=1, amount=121, request="win")
    clock[0] += 300
    for user in (2, None):
        state = run("read", user)
        assert "library" not in state and not state["orders"]
        assert "email" not in state["lots"][0]["bids"][0]
        with pytest.raises(ValueError):
            run("cancel", user, lot=1, acknowledged=True)
    run("refund", 0, lot=1, reason="描述不符")
    assert run("read", 1)["orders"][0]["refund"] == 12100
    assert run("read", 1)["streak"] == 0


def test_permissions_and_freeze(sale, monkeypatch):
    run, _ = sale
    for op in a.HOST_ACTIONS:
        with pytest.raises(ValueError):
            run(op, 2)
    for op in ("archive", "prepare", "start", "withdraw"):
        with pytest.raises(ValueError):
            run(op, id=1, archived=True)
    with pytest.raises(ValueError):
        run("bid", None, lot=1, amount=101, request="1")
    monkeypatch.delenv("RIVE_TEST")
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    with pytest.raises(ValueError):
        run("bid", 1, lot=1, amount=101, request="2")


def test_recovery_and_pickup(sale):
    run, clock = sale
    run("bid", 1, lot=2, amount=113, request="win")
    clock[0] = 1301
    a.init()
    run("read", 1)
    a.init()
    run("ready", lot=2, place="画廊", window="上午")
    code = run("read", 1)["orders"][0]["delivery"]["code"]
    run("pickup", 0, lot=2, code=code)
    with pytest.raises(ValueError):
        run("cancel", 1, lot=2, acknowledged=True)
    assert len(run("read", 1)["orders"][0]["events"]) == 3


def test_append_live_and_next_sale(sale):
    run, clock = sale
    def upload(name):
        return run("save", name=name, artist="林", width=45, height=60,
                   price=101, step=5, images=[a.IMAGES[0]])

    run("bid", 1, lot=1, amount=101, request="opening")
    clock[0] += 90
    before = upload("D")
    version = before["version"]
    with pytest.raises(ValueError):
        run("append", 1, id=4, version=version)
    with pytest.raises(ValueError):
        run("append", id=4, version=version-1)
    after = run("append", id=4, version=version)
    assert after["lots"][:3] == before["lots"]
    assert after["lots"][3]["end"] == clock[0] + 300
    with pytest.raises(ValueError):
        run("append", id=4, version=after["version"])
    clock[0] += 220
    assert run("read")["stage"] == "live"
    run("bid", 2, lot=4, amount=101, request="additional")
    clock[0] += 200
    ended = upload("E")
    assert ended["stage"] == "ended"
    with pytest.raises(ValueError):
        run("append", id=5, version=ended["version"])
    data = dict(title="新场", duration=3, version=ended["version"], relist=True, start=True, public=True)
    with pytest.raises(ValueError):
        run("prepare", **data, items=[dict(id=5, price=0, step=2)])
    assert run("read")["stage"] == "ended"
    live = run("prepare", **data, items=[dict(id=5, price=90, step=2)])
    assert live["stage"] == "live"
    assert live["lots"][0]["end"] == clock[0] + 180
    assert len(live["orders"]) == 2


def test_relist_unsold(sale):
    run, clock = sale
    run("bid", 1, lot=1, amount=101, request="first")
    clock[0] += 400
    ended = run("read")
    data = dict(version=ended["version"], title="再拍", duration=3, relist=True,
                items=[dict(id=2, price=88, step=2)])
    with pytest.raises(ValueError):
        run("prepare", 1, **data)
    with pytest.raises(ValueError):
        run("prepare", **(data | dict(items=[dict(id=1, price=88, step=2)])))
    preview = run("prepare", **data)
    assert preview["orders"][0]["artwork"]["name"] == "A"
    assert [item["id"] for item in preview["lots"]] == [2]
    assert run("start")["lots"][0]["minimum"] == 88
    run("bid", 2, lot=2, amount=88, request="second")
    clock[0] += 400
    assert len(run("read")["orders"]) == 2


def test_subscription_and_changed_price(sale, monkeypatch):
    run, clock = sale
    monkeypatch.setattr(reminders, "allowed", lambda email: True)
    sent = []
    monkeypatch.setattr(reminders, "deliver", lambda *args: sent.append(args))
    state = run("subscribe", 1, lot=1, enabled=True)
    assert state["subscriptions"] == [1]
    assert run("read", 2)["subscriptions"] == []
    run("bid", 1, lot=1, amount=101, request="initial", expectedCount=0)
    with pytest.raises(ValueError, match="重新确认"):
        run("bid", 2, lot=1, amount=150, request="stale", expectedCount=0)
    run("bid", 2, lot=1, amount=150, request="updated", expectedCount=1)
    reminders.process(accounts.DB, clock[0])
    assert len(sent) == 1 and sent[0][0] == "one@example.org"
    clock[0] += 275
    reminders.process(accounts.DB, clock[0])
    reminders.process(accounts.DB, clock[0])
    assert len(sent) == 2
    assert run("subscribe", 1, lot=1, enabled=False)["subscriptions"] == []


def test_preview_and_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(accounts, "DB", tmp_path / "empty.db")
    accounts.init()
    a.init()
    host = dict(email="owner", host=True)

    def run(op, **data):
        return a.run(host, op, data)

    run("save", name="A", artist="B", width=1, height=2, price=100, step=5, images=[a.IMAGES[0]])
    run("prepare", items=[1], public=False, duration=3, title="test")
    assert a.run(None, "read", {})["lots"] == []
    with pytest.raises(ValueError):
        run("prepare", items=[1, 1], duration=3, title="test")
    run("prepare", items=[1], duration=3, title="test")
    assert a.run(None, "read", {})["lots"][0]["name"] == "A"
    monkeypatch.delenv("RIVE_TEST", raising=False)
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    with pytest.raises(ValueError, match="付款"):
        run("start")
    with pytest.raises(ValueError, match="付款"):
        run("prepare", items=[1], duration=3, title="test", start=True, public=True)
    assert run("read")["stage"] == "preview"
    monkeypatch.setenv("RIVE_TEST", "1")
    run("prepare", items=[], duration=3, title="test")
    with pytest.raises(ValueError):
        run("start")


def test_private_receipt_and_paged_history(sale):
    run, _ = sale
    for i in range(64):
        run("bid", 1 + i % 2, lot=1, amount=101 + 5 * i, request=str(i))
    visitor = run("read", None)["lots"][0]
    assert len(visitor["bids"]) == 3 and visitor["count"] == 64
    assert not visitor["mine"] and all("email" not in row for row in visitor["bids"])
    assert run("read", 1, check="20")["receipt"] == dict(lot=1, amount=201)
    assert run("read", 2, check="20")["receipt"] is None
    with pytest.raises(ValueError):
        run("history", None, lot=1, personal=True)
    first = run("history", None, lot=1)
    run("bid", 1, lot=1, amount=421, request="new")
    second = run("history", None, lot=1, before=first["before"])
    assert [r["amount"] for r in first["rows"] + second["rows"]] == list(range(416, 100, -5))
    assert not second["before"]
    mine = run("history", 2, lot=1, personal=True)
    assert [r["amount"] for r in mine["rows"]] == list(range(416, 100, -10))
    with pytest.raises(ValueError):
        run("history", 1, lot=1, before=-1)


def test_large_sale(tmp_path, monkeypatch):
    """Measure changed snapshots separately from the no-change poll and settlement."""
    import json
    import sqlite3
    import time

    monkeypatch.setattr(accounts, "DB", tmp_path / "benchmark.db")
    monkeypatch.setenv("RIVE_TEST", "1")
    accounts.init()
    a.init()
    clock = [1000]
    monkeypatch.setattr(a, "now", lambda: clock[0])
    host = dict(email="owner", host=True)
    buyer = dict(email="buyer@example.org")
    a.run(buyer, "bind", dict(method="ok", consent=True))
    for i in range(36):
        a.run(
            host,
            "save",
            dict(name=str(i), artist="林", width=10, height=20, price=100, step=5, images=[a.IMAGES[0]]),
        )
    a.run(host, "prepare", dict(items=list(range(1, 37)), duration=3, title="test"))
    a.run(host, "start", {})
    with sqlite3.connect(accounts.DB) as db:
        db.executemany(
            "INSERT INTO bids(lot,email,amount,stamp,request) VALUES(?,?,?,?,?)",
            [(i % 36 + 1, "buyer@example.org", 100 + i * 5, 1000, str(i)) for i in range(1800)],
        )
        db.execute(
            "UPDATE lots SET leader='buyer@example.org',price=(SELECT max(amount) FROM bids WHERE lot=lots.id)"
        )
    db.close()
    full = a.run(None, "read", {})
    assert sum(l["count"] for l in full["lots"]) == 1800
    assert sum(len(l["bids"]) for l in full["lots"]) == 108

    def read(since):
        start = time.perf_counter()
        body = json.dumps(a.run(None, "read", dict(since=since)))
        return (time.perf_counter() - start) * 1000, len(body)

    for token in (None, full["revision"]):
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            samples = sorted(pool.map(read, [token] * 40))
        print("snapshot p50/p95 ms, bytes", samples[19], samples[37])
    clock[0] = 1180
    start = time.perf_counter()
    state = a.run(buyer, "read", {})
    print("36 close+read ms", round((time.perf_counter() - start) * 1000, 2))
    assert len(state["orders"]) == 36
    assert all(o["status"] == "paid" for o in state["orders"])


def test_load(sale):
    run, _ = sale
    import time

    def timed(i):
        start = time.perf_counter()
        run("read", i % 3)
        return (time.perf_counter() - start) * 1000

    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        samples = sorted(pool.map(timed, range(80)))
    print("read p50/p95 in ms", round(samples[40], 2), round(samples[75], 2))
    assert len(samples) == 80


def test_bid(sale):
    run, clock = sale
    with pytest.raises(ValueError):
        run("stop", 1)
    with pytest.raises(ValueError):
        run("bid", 1, lot=1, amount=101.5, request="a")
    run("bid", 1, lot=1, amount=101, request="a")
    assert a.suggest(101, 5) == 112
    assert run("read", 1)["lots"][0]["end"] == 1300
    with pytest.raises(ValueError):
        run("bid", 1, lot=1, amount=110, request="b")
    clock[0] = 1120
    run("bid", 2, lot=1, amount=106, request="c")
    clock[0] = 1299
    run("bid", 1, lot=1, amount=112, request="d")
    clock[0] = 1300
    with pytest.raises(ValueError):
        run("bid", 2, lot=2, amount=120, request="e")
    state = run("read")
    assert state["lots"][0]["end"] == 1479
    assert state["lots"][1]["status"] == "unsold"
    with pytest.raises(ValueError):
        run("stop", version=0)
    run("stop", version=state["version"])
    assert run("read", 2)["orders"] == []
    assert run("read", 1)["orders"][0]["status"] == "paid"


def test_race(sale):
    run, _ = sale

    def send(i):
        try:
            run("bid", i, lot=1, amount=102, request="r")
            return True
        except ValueError:
            return False

    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        outcomes = list(pool.map(send, [1, 2]))
    assert sum(outcomes) == 1
    assert send(outcomes.index(True) + 1)
    assert len(run("read")["lots"][0]["bids"]) == 1


def test_orders(sale):
    run, clock = sale
    for item in [1, 2, 3]:
        run("bid", 1, lot=item, amount=101, request=str(item))
    clock[0] = 1300
    for item in [1, 2, 3]:
        run("cancel", 1, lot=item, acknowledged=True)
    state = run("read", 1)
    assert state["until"] == 1300 + 7 * 86400
    assert state["orders"][0]["refund"] == 9090
    assert state["lots"][0]["status"] == "sold"
    clock[0] += 7 * 86400
    assert not run("read", 1)["until"]


def test_failure(sale):
    run, clock = sale
    run("bind", 1, method="fail", consent=True)
    for item in [1, 2]:
        run("bid", 1, lot=item, amount=101, request=str(item))
    clock[0] = 1300
    assert run("read", 1)["orders"][0]["status"] == "failed"
    run("bind", 1, method="ok", consent=True)
    run("pay", 1, lot=1)
    clock[0] += 86400
    with pytest.raises(ValueError):
        run("cancel", 1, lot=1, acknowledged=True)
    assert run("read", 1)["orders"][1]["fee"] == 1010
