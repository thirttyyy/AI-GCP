"""Exercise the synthetic GT-417 and SAE workflows in a disposable local demo.

Requires the optional Playwright package and Chromium. Run with --exercise
only against a new, offline demo. This script creates records and signs proposals.
"""
import argparse
import re

from playwright.sync_api import Page, Route, expect, sync_playwright


def switch(page: Page, user: str) -> None:
    with page.expect_response("**/api/session") as session:
        page.locator("#who").select_option(user)
    assert session.value.ok
    expect(page.locator("#who")).to_have_value(user)


def approve(page: Page) -> None:
    page.locator("[data-pact=accept]").click()
    page.locator("#ack").check()
    with page.expect_response("**/act") as result:
        page.locator("[data-dlg=accept]").click()
    assert result.value.ok, "Proposal approval failed"
    expect(page.locator("#dlg")).not_to_be_visible()


def check_supplements(page: Page) -> None:
    """Hold the last response, then interrupt the second write and retry it."""
    delayed: list[Route] = []
    sent: list[str] = []

    def save(route: Route) -> None:
        sent.append(route.request.post_data_json["kind"])
        if len(sent) == 2:
            route.fulfill(status=503, json={"detail": "Temporary failure in browser test"})
        else:
            route.continue_()

    page.locator('[data-sact="materials.add"]').first.click()
    submit = page.locator('[data-dlg="material"]')
    loaded = page.locator("#suplist [data-fkind]")
    page.route("**/files/hgr**", delayed.append)
    for key in ("subi-gcp", "icf-v1.1", "hgr"):
        page.locator(f'[data-casefile="{key}"]').click()
    expect(loaded).to_have_count(2)
    expect(submit).to_be_disabled()
    expect(page.locator("#suplist .pending")).to_have_count(1)
    assert len(delayed) == 1
    delayed[0].continue_()
    expect(loaded).to_have_count(3)
    expect(submit).to_be_enabled()

    page.route("**/api/studies/*/materials", save)
    submit.click()
    expect(loaded).to_have_count(2)
    expect(page.locator("#superror")).to_contain_text("本次已提交 1 份")
    expect(page.locator('[data-casefile="subi-gcp"]')).to_be_disabled()
    expect(submit).to_be_enabled()
    submit.click()
    expect(page.locator("#dlg")).not_to_be_visible()
    assert sent == ["研究者资质", "知情同意书", "知情同意书", "人遗材料"], sent
    page.unroute("**/api/studies/*/materials")
    print("OK: delayed file blocked submission and retry skipped the accepted document")


def check_startup(page: Page, base: str) -> None:
    page.goto(base + "/#new-study")
    page.locator('[data-case="gt417"]').click()
    expect(page.locator("#flist [data-fkind]")).to_have_count(9)
    page.locator("[data-act=apply]").click()
    page.locator('#view a[href^="#proposal/"]').first.click()
    expect(page.locator("#view h1")).to_contain_text("GT-417")
    switch(page, "u-zhang-office")
    approve(page)
    page.locator('#view .export a[href^="#study/"]').first.click()
    expect(page.locator("#view h1")).to_contain_text("GT-417")
    switch(page, "u-wang-crc")
    page.locator('[data-sact="params.update"]').first.click()
    page.locator("#ptarget").fill("24")
    page.locator("[data-dlg=params]").click()
    expect(page.locator("#dlg")).not_to_be_visible()
    expect(page.locator('[data-sact="params.update"]')).to_have_count(0)
    check_supplements(page)
    # A successful re-review clears the notice about the updated consent form.
    stale = page.get_by_text("知情同意书已更新", exact=False)
    expect(stale.first).to_be_visible()
    page.locator('[data-sact="prereview.run"]').first.click()
    expect(stale).to_have_count(0)

    def complete(key: str) -> None:
        page.locator(f'[data-sact="{key}"]:enabled').first.click()
        page.locator("[data-dlg=sact]").click()
        expect(page.locator("#dlg")).not_to_be_visible()

    switch(page, "u-zhang-office")
    complete("sci.pass")
    complete("startup.approve")
    switch(page, "u-wang-crc")
    complete("ethics.submit")
    switch(page, "u-sun-ec")
    complete("ethics.record")
    switch(page, "u-zhang-office")
    complete("contract.sign")
    complete("hgr.file")
    complete("kickoff.done")
    expect(page.get_by_text("实施中", exact=True).first).to_be_visible()
    print("OK: study accepted, corrected and activated with four demo identities")


def check_safety(page: Page, base: str) -> None:
    switch(page, "u-wang-crc")
    page.goto(base + "/#study/GCP-2026-001/safety")
    page.locator("[data-sae]").first.click()
    page.wait_for_url(re.compile(r"#proposal/\d+"))
    expect(page.locator("[data-sf]:disabled")).to_have_count(4)
    approve(page)
    expect(page.get_by_text("待签署", exact=True).first).to_be_visible()
    switch(page, "u-li-pi")
    expect(page.locator("[data-sf]:enabled")).to_have_count(6)
    for control in page.locator("[data-sf]").all():
        control.select_option(index=1)  # Test fixture values only.
    approve(page)
    expect(page.get_by_text("已核验", exact=True).first).to_be_visible()
    expect(page.locator(".versions > li")).to_have_count(3)
    print("OK: four investigator-only fields and three versions of the simulated report")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8088)
    parser.add_argument("--exercise", action="store_true", required=True, help="Write to a disposable demo")
    args = parser.parse_args()
    base = f"http://127.0.0.1:{args.port}"
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page(locale="zh-CN", reduced_motion="reduce")
            me = page.request.get(base + "/api/me").json()
            if not (me["demo"] and not me["model_configured"] and me["permission_mode"] == "confirm"):
                raise RuntimeError("Requires a new offline demo in confirm mode")
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.set_default_timeout(15_000)
            expect.set_options(timeout=15_000)
            check_startup(page, base)
            check_safety(page, base)
            assert not errors, errors
        finally:
            browser.close()


if __name__ == "__main__":
    main()
