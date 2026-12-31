import payments


def test_consent_replay_and_account_boundary(sale, monkeypatch):
    import pytest

    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_fictional")
    monkeypatch.delenv("RIVE_TEST")

    def remote(path, fields=None, key=None):
        if path == "customers":
            return {"id": "cus_mock"}
        if path == "checkout/sessions":
            return {"id": "cs_mock", "url": "https://checkout.stripe.com/mock"}
        assert path == "checkout/sessions/cs_mock?expand[]=setup_intent"
        return dict(
            mode="setup",
            customer="cus_mock",
            setup_intent=dict(status="succeeded", customer="cus_mock", payment_method="pm_card"),
        )

    monkeypatch.setattr(payments, "api", remote)
    origin = "http://127.0.0.1:8766"
    with pytest.raises(ValueError):
        payments.bind("a@example.org", {"op": "checkout"}, origin)
    parameters = dict(op="checkout", consent=True)
    payments.bind("a@example.org", parameters, origin)
    check = dict(op="verify", session="cs_mock")
    with pytest.raises(ValueError):
        payments.bind("b@example.org", check, origin)
    assert payments.bind("a@example.org", check, origin)["verified"]
    with pytest.raises(ValueError):
        payments.bind("a@example.org", check, origin)


def test_unknown_payment_outside_retry_window(sale, monkeypatch):
    import sqlite3

    import accounts

    run, clock = sale
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_fictional")
    monkeypatch.delenv("RIVE_TEST")

    def forbidden(*args):
        raise AssertionError("do not retry unknown charges past the cutoff")

    monkeypatch.setattr(payments, "api", forbidden)
    with sqlite3.connect(accounts.DB) as db:
        db.execute("UPDATE wallets SET method='cus_test:pm_test'")
    run("bid", 1, lot=1, amount=101, request="r")
    clock[0] = 1300
    run("read", 1)
    clock[0] += 86400
    payments.process(clock[0])
    assert run("read", 1)["orders"][0]["status"] == "review"


def test_retry_and_refund(sale, monkeypatch):
    run, clock = sale
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_fictional")
    monkeypatch.delenv("RIVE_TEST")
    calls = []

    def remote(path, fields=None, key=None):
        calls.append((path, fields, key))
        if len(calls) == 1:
            raise TimeoutError()
        if path == "refunds":
            return dict(
                id="re_test", status="succeeded", amount=9090, currency="cad", payment_intent="pi_test"
            )
        return dict(
            id="pi_test",
            status="succeeded",
            amount=10100,
            currency="cad",
            customer="cus_test",
            payment_method="pm_test",
        )

    monkeypatch.setattr(payments, "api", remote)
    import sqlite3

    import accounts

    with sqlite3.connect(accounts.DB) as db:
        db.execute("UPDATE wallets SET method='cus_test:pm_test'")
    run("bid", 1, lot=1, amount=101, request="abc")
    clock[0] = 1300
    assert run("read", 1)["orders"][0]["status"] == "pending"
    payments.process(clock[0])
    clock[0] += 35
    payments.process(clock[0])
    assert calls[0] == calls[1]
    assert run("read", 1)["orders"][0]["status"] == "paid"
    run("cancel", 1, lot=1, acknowledged=True)
    payments.process(clock[0])
    assert run("read", 1)["orders"][0]["refund"] == 9090
    assert len(calls) == 3


def test_pending_is_reconciled_by_original_id(sale, monkeypatch):
    import sqlite3

    import accounts

    run, clock = sale
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_fictional")
    monkeypatch.delenv("RIVE_TEST")
    with sqlite3.connect(accounts.DB) as db:
        db.execute("UPDATE wallets SET method='cus_test:pm_card'")
    db.close()
    calls = []

    def remote(path, fields=None, key=None):
        calls.append((path, key))
        status = "processing" if len(calls) == 1 else "succeeded"
        return dict(
            id="pi_poll",
            status=status,
            amount=10100,
            currency="cad",
            customer="cus_test",
            payment_method="pm_card",
        )

    monkeypatch.setattr(payments, "api", remote)
    run("bid", 1, lot=1, amount=101, request="pending")
    clock[0] = 1300
    run("read", 1)
    payments.process(clock[0])
    assert run("read", 1)["orders"][0]["status"] == "pending"
    clock[0] += 31
    payments.process(clock[0])
    payments.process(clock[0] + 60)
    assert len(calls) == 2 and calls[1] == ("payment_intents/pi_poll", None)
    assert [e["status"] for e in run("read", 1)["orders"][0]["events"]] == ["pending", "paid"]


def test_mismatched_payment_reference(sale, monkeypatch):
    import sqlite3

    import accounts

    run, clock = sale
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_fictional")
    monkeypatch.delenv("RIVE_TEST")
    with sqlite3.connect(accounts.DB) as db:
        db.execute("UPDATE wallets SET method='cus_owner:pm_card'")
    db.close()
    run("bid", 1, lot=1, amount=101, request="wrong")
    clock[0] = 1300
    run("read", 1)

    def another_card(*args):
        return dict(
            id="pi_other",
            status="succeeded",
            amount=10100,
            currency="cad",
            customer="cus_other",
            payment_method="pm_card",
        )

    monkeypatch.setattr(payments, "api", another_card)
    payments.process(clock[0])
    assert run("read", 1)["orders"][0]["status"] == "review"


def test_decline_rebind_retry_and_wrong_refund(sale, monkeypatch):
    import sqlite3

    import accounts

    run, clock = sale
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_fictional")
    monkeypatch.delenv("RIVE_TEST")

    def card(method):
        with sqlite3.connect(accounts.DB) as db:
            db.execute("UPDATE wallets SET method=?", ("cus_one:" + method,))
        db.close()

    calls = []

    def reply(path, fields=None, key=None):
        calls.append(key)
        if path == "refunds":
            return dict(
                id="re_bad", payment_intent="pi_wrong", amount=9090, currency="cad", status="succeeded"
            )
        if fields["payment_method"] == "pm_first":
            return dict(
                id="pi_first",
                customer="cus_one",
                payment_method=None,
                status="requires_payment_method",
                amount=10100,
                currency="cad",
            )
        return dict(
            id="pi_second",
            customer="cus_one",
            payment_method="pm_second",
            status="succeeded",
            amount=10100,
            currency="cad",
        )

    monkeypatch.setattr(payments, "api", reply)
    card("pm_first")
    run("bid", 1, lot=1, amount=101, request="declined")
    clock[0] = 1300
    run("read", 1)
    payments.process(clock[0])
    assert run("read", 1)["orders"][0]["status"] == "failed"
    card("pm_second")
    run("pay", 1, lot=1)
    payments.process(clock[0])
    run("cancel", 1, lot=1, acknowledged=True)
    payments.process(clock[0])
    assert len(set(calls)) == 3
    assert run("read", 1)["orders"][0]["status"] == "review"


def test_live_key_blocked(monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_live_disabled")
    assert not payments.enabled()
