import pytest


def test_manual_shipping(sale, monkeypatch):
    run, clock = sale
    monkeypatch.delenv("RIVE_SHIPPING", raising=False)
    run("bid", 1, lot=1, amount=112, request="ship")
    clock[0] = 1300
    details = dict(lot=1, recipient="Lin", address="A1 · Toronto ON", phone="4160000000")
    with pytest.raises(ValueError):
        run("address", 1, **details)
    monkeypatch.setenv("RIVE_SHIPPING", "1")
    with pytest.raises(ValueError):
        run("address", 2, **details)
    run("address", 1, **details)
    d = run("read")["orders"][0]["delivery"]
    assert d["address"] == details["address"]
    shipment = dict(lot=1, carrier="Post", tracking="ON-001", version=d["version"])
    with pytest.raises(ValueError):
        run("ship", **shipment)
    clock[0] += 86400
    run("address", 1, **(details | dict(address="B2 · Montreal")))
    with pytest.raises(ValueError):
        run("ship", **shipment)
    shipment["version"] = run("read")["orders"][0]["delivery"]["version"]
    run("ship", **shipment)
    assert run("read", 1)["orders"][0]["delivery"]["tracking"] == "ON-001"
    assert run("read", 2)["orders"] == []
    for op, who in [("address", 1), ("pickup", 0), ("ship", 0), ("receive", 2), ("refund", 0)]:
        with pytest.raises(ValueError):
            run(op, who, **shipment, reason="无法交付")
    monkeypatch.delenv("RIVE_SHIPPING")
    run("receive", 1, lot=1)
    final = run("read", 1)["orders"][0]
    assert final["status"] == "delivered" and "address" not in final["delivery"]


def test_paid_pickup(sale):
    run, clock = sale
    run("bid", 1, lot=1, amount=150, request="first")
    clock[0] = 1300
    with pytest.raises(ValueError):
        run("pickup", lot=1)
    run("ready", lot=1, place="前台 A", window="周六 14:00–16:00 ET")
    buyer = run("read", 1)["orders"][0]
    assert buyer["delivery"]["place"] == "前台 A"
    code = buyer["delivery"]["code"]
    assert code and "code" not in run("read")["orders"][0]["delivery"]
    assert run("read", 2)["orders"] == []
    for op, who in [("ready", 1), ("pickup", 2), ("pickup", 1)]:
        with pytest.raises(ValueError):
            run(op, who, lot=1, code=code, place="x", window="y")
    with pytest.raises(ValueError):
        run("pickup", lot=1, code="wrong")
    run("pickup", lot=1, code=code)
    result = run("read", 1)["orders"][0]
    assert result["status"] == "picked" and "code" not in result["delivery"]
    with pytest.raises(ValueError):
        run("pickup", lot=1, code=code)
