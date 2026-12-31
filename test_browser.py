"""Chrome integration QA, isolated temporary database. Requires Playwright for QA only."""


def check_wall(wall):
    for width in (1280, 1920):
        wall.set_viewport_size(dict(width=width, height=width * 9 // 16))
        for qty in range(1, 8):
            layout = wall.evaluate(
                """qty=>{
                        const old=state.lots
                        state.lots=Array.from({length:qty},(_,i)=>({...old[0],id:i+1}))
                        render(true)
                        const cards=Array.from(document.querySelectorAll('article'))
                        const fits=cards.every(c=>c.getBoundingClientRect().bottom<=innerHeight+1
                            && c.querySelector('img').getBoundingClientRect().height>50)
                        state.lots=old
                        render(true)
                        return [cards.length,fits]
                    }""",
                qty,
            )
            assert layout == [min(6, qty), True], (qty, width, layout)
    wall.wait_for_selector("article .qr")


import threading
from time import perf_counter

import pytest

import accounts
import auction

pw = pytest.importorskip("playwright.sync_api")


def test_live_browser(tmp_path, monkeypatch):
    monkeypatch.setattr(accounts, "DB", tmp_path / "ui.db")
    monkeypatch.setenv("RIVE_TEST", "1")
    monkeypatch.delenv("RIVE_ORIGIN", raising=False)
    accounts.init()
    auction.init()
    server = accounts.ThreadingHTTPServer(("127.0.0.1", 0), accounts.Handler)
    url = f"http://127.0.0.1:{server.server_port}/"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    errors = []
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")

        def visit(view, width):
            page = browser.new_page(viewport=dict(width=width, height=844))
            page.set_default_timeout(4500)
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(url + view)
            page.wait_for_selector("nav a", state="attached")
            return page

        def register(page, name):
            page.locator("#user button").last.click()
            page.fill("[name=name]", name)
            page.fill("[name=email]", name + "@example.org")
            page.fill("[name=password]", "password1234")
            page.click("#auth .cta")
            page.wait_for_selector("dialog", state="hidden")

        try:
            secret = accounts.create_admin()
            host = visit("#activate/" + secret, 1400)
            host.fill("#adminPassword", "local-gallery-test")
            host.fill("#adminRepeat", "local-gallery-test")
            host.click("#adminSetup .cta")
            host.wait_for_selector('a[href="#library"]')
            assert secret not in host.url
            host.locator("#user button").first.click()
            host.locator("dialog button").last.click()
            host.wait_for_selector('nav a[href="#admin"]')
            host.click('nav a[href="#admin"]')
            host.click("main .cta")
            assert host.input_value("#auth [name=email]") == "admin"
            assert host.locator("#auth [name=email]").evaluate("el => el.readOnly && el.type === 'text'")
            assert host.locator("#auth [name=password]").evaluate("el => document.activeElement === el")
            host.fill("#auth [name=password]", "local-gallery-test")
            host.click("#auth .cta")
            host.wait_for_selector('nav a[href="#library"]')
            host.reload()
            visitor = visit("", 360)
            visitor.wait_for_selector("#opening")
            host.wait_for_selector('a[href="#library"]')
            assert host.locator('nav a[href="#library"]').count() == 1
            assert visitor.request.get(url + "image/1").status == 404
            assert visitor.request.get(url + "accounts.sqlite3").status == 404
            assert visitor.request.get(url + "auction-prototype.html").status == 404
            host.locator('nav a[href="#library"]').click()
            host.click('nav a[href="#"]')
            host.click("[data-upload]")
            assert visitor.locator("[data-upload]").count() == 0
            for key, value in dict(
                name="Art", artist="Test", width="34", height="88", price="100"
            ).items():
                host.fill(f"#edit [name={key}]", value)
            host.set_input_files("#images", str(accounts.ROOT / "DT1945.jpg"))
            host.click("#edit .cta")
            host.wait_for_selector(".entry")
            assert visitor.request.get(url + "image/1").status == 404
            host.click('nav a[href="#"]')
            host.wait_for_selector("text=待加入本场 · 仅管理员可见")
            host.click("[data-add-lot]")
            host.wait_for_selector("#setupLots")
            host.wait_for_selector("main .entry")
            with host.expect_response(lambda response: response.url == url + "api") as saved:
                host.get_by_text("保存草稿").click()
            assert saved.value.ok
            host.reload()
            host.wait_for_selector("main .entry")
            assert visitor.request.get(url + "image/1").status == 404
            host.on("dialog", lambda dialog: dialog.accept())
            host.get_by_text("保存并开拍").click()
            host.wait_for_selector(".entry time")
            assert visitor.request.get(url + "image/1").status == 200
            visitor.wait_for_selector("article a")
            assert visitor.evaluate("document.body.scrollWidth<=innerWidth")
            visitor.click(".save-art")
            visitor.get_by_text("已收藏", exact=True).first.click()
            visitor.reload()
            visitor.wait_for_selector('.save-art[aria-pressed="true"]')
            assert visitor.locator(".painting").count() == 1
            buyer = visit("#lot/1", 390)
            register(buyer, "bidder")
            stale = buyer.request.post(
                url + "api",
                data={"op": "bind", "method": "ok", "consent": True},
                headers={"Origin": url.rstrip("/"), "X-Account": "other@example.org"},
            )
            assert stale.status == 409
            denied = buyer.request.post(
                url + "api",
                data={"op": "save", "host": True, "name": "unauthorized"},
                headers={"Origin": url.rstrip("/"), "X-Account": "bidder@example.org"},
            )
            assert denied.status == 400 and "主办方" in denied.json()["error"]
            assert not buyer.locator('a[href="#host"]').count()
            buyer.click("[data-bid]")
            buyer.check("#agree")
            buyer.click("dialog .cta")
            buyer.fill("#offer", "1")
            assert buyer.is_disabled("#confirmBid")
            buyer.fill("#offer", "100")
            wall = visit("#screen", 1920)
            wall.wait_for_selector("article .qr")
            assert wall.evaluate(
                "document.querySelector('article').getBoundingClientRect().bottom<=innerHeight"
            )
            assert wall.evaluate("document.querySelector('.qr').naturalWidth>0")
            start = perf_counter()
            buyer.click("#confirmBid")
            buyer.wait_for_selector("dialog", state="hidden")
            accepted = perf_counter()
            host.locator("main").get_by_text("bidder", exact=False).first.wait_for()
            synced = perf_counter()
            wall.locator("main").get_by_text("bidder", exact=False).first.wait_for()
            projected = perf_counter()
            load_ms = buyer.evaluate(
                "performance.getEntriesByType('resource').find(e=>e.name.includes('/image/1')).duration"
            )
            print(
                f"QA confirm={(accepted - start) * 1000:.0f}ms host={(synced - start) * 1000:.0f}ms wall={(projected - start) * 1000:.0f}ms image={load_ms:.0f}ms"
            )
            visitor.click("article a")
            visitor.wait_for_selector("[data-bid]")
            visitor.get_by_text("上墙尺寸", exact=True).click()
            visitor.wait_for_selector(".scale-room img")
            visitor.keyboard.press("Escape")
            assert visitor.locator(".offer-bar").evaluate("el=>getComputedStyle(el).position==='fixed'")
            assert visitor.evaluate("document.body.scrollWidth<=innerWidth")
            visitor.evaluate("showBids(1)")
            visitor.locator("dialog").get_by_text("bidder", exact=False).first.wait_for()
            visitor.keyboard.press("Escape")
            register(visitor, "other")
            visitor.click("[data-bid]")
            visitor.check("#agree")
            visitor.click("dialog .cta")
            visitor.fill("#offer", "150")
            # The server commits, but the buyer loses the POST response.
            lost = []

            def drop_reply(route):
                acknowledged = route.fetch()
                assert acknowledged.ok
                lost.append(acknowledged.json()["lots"][0]["current"])
                route.abort()

            visitor.route("**/api", drop_reply, times=1)
            visitor.click("#confirmBid")
            visitor.wait_for_selector("[data-bid]:disabled")
            visitor.wait_for_selector("dialog", state="hidden")
            assert lost == [150]
            assert visitor.evaluate("state.lots[0].count") == 2
            assert visitor.evaluate("sessionStorage.getItem('checkBid')===null")

            buyer.wait_for_selector("[data-bid]:enabled")
            buyer.click("[data-bid]")
            buyer.fill("#offer", "200")
            buyer.click("#confirmBid")
            buyer.wait_for_selector("dialog", state="hidden")
            for screen in (host, wall):
                screen.locator("main").get_by_text("CA$200", exact=True).first.wait_for()
            check_wall(wall)
            host.click(".entry .cta")
            wall.wait_for_selector(".split .qr")
            buyer.context.set_offline(True)
            buyer.wait_for_selector("#offline")
            buyer.context.set_offline(False)
            buyer.wait_for_selector("#offline", state="hidden")
            assert not buyer.locator("[data-bid]").is_enabled()
            host.click(".danger")
            host.click("dialog .cta")
            buyer.locator('a[href="#orders"]').first.click()
            buyer.wait_for_selector(".entry .outline")
            buyer.click(".entry .outline")
            buyer.click("dialog .cta")
            buyer.locator("main").get_by_text("退款", exact=False).first.wait_for()
            buyer.reload()
            buyer.wait_for_selector(".entry")
            buyer.locator("#user button").first.click()
            buyer.locator("dialog button").last.click()
            buyer.wait_for_selector("#user button:nth-child(2)")
            assert "bidder@example.org" not in buyer.locator("body").inner_text()
            host.click("nav a[href='#']")
            host.click("[data-upload]")
            for key, value in dict(name="Second", artist="Test", width="34", height="88", price="120").items():
                host.fill(f"#edit [name={key}]", value)
            host.set_input_files("#images", str(accounts.ROOT / "DT1945.jpg"))
            host.click("#edit .cta")
            host.get_by_text("加入新场次", exact=True).first.click()
            host.wait_for_selector("#setupLots")
            host.get_by_text("保存并开拍").click()
            host.wait_for_selector(".entry time")
            host.wait_for_url("**/#host")
            host.click("[data-upload]")
            for key, value in dict(name="Third", artist="Test", width="34", height="88", price="130").items():
                host.fill(f"#edit [name={key}]", value)
            host.set_input_files("#images", str(accounts.ROOT / "DT1945.jpg"))
            host.click("#edit .cta")
            host.get_by_text("追加到本场并开拍", exact=True).first.click()
            host.wait_for_selector(".entry time >> nth=1")
            host.click(".danger")
            host.click("dialog .cta")
            host.wait_for_selector("[data-relist]")
            assert host.locator("[data-relist]:checked").count() == 2
            host.get_by_text("安排所选作品").click()
            host.wait_for_selector("#setupLots")
            assert host.locator("main .entry").count() == 2
            assert host.locator("[data-relist]").count() == 0
            monkeypatch.delenv("RIVE_TEST")
            monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
            host.reload()
            host.wait_for_selector("[data-relist]")
            host.get_by_text("安排所选作品").click()
            host.wait_for_selector("#setupLots")
            assert host.get_by_text("保存并开拍", exact=True).is_disabled()
            host.get_by_text("开放预览", exact=True).click()
            visitor.goto(url)
            visitor.wait_for_selector(".collection article >> nth=1")
            assert visitor.locator(".collection article").count() == 2
            assert visitor.evaluate("document.body.scrollWidth <= innerWidth")
            for page in [host, buyer, wall]:
                assert page.evaluate("document.body.scrollWidth <= innerWidth")
            assert not errors
        finally:
            print(errors)
            browser.close()
            server.shutdown()
            server.server_close()
