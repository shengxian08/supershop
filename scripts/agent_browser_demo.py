# ruff: noqa: RUF001 -- Chinese demo text and exact UI labels use Chinese punctuation.
"""Headless browser verification against the owned synthetic portfolio server."""

import json
import re
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:18202"


def main():
    output = ROOT / "artifacts/agent-deepening/demo"
    output.mkdir(parents=True, exist_ok=True)
    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(BASE + "/demo?role=customer")
            page.wait_for_load_state("networkidle")
            page.get_by_label("账号", exact=True).fill("linxiao")
            page.get_by_label("密码", exact=True).fill("demo2026")
            page.get_by_role("button", name=re.compile("登录顾客空间")).click()
            page.wait_for_load_state("networkidle")
            page.get_by_label("任务方向").select_option("shopping")
            page.get_by_label("消息", exact=True).fill(
                "多条件选购：数码，预算500元人民币，比较候选"
            )
            page.get_by_role("button", name="发送消息", exact=True).click()
            expect(page.get_by_role("region", name="任务核查结果")).to_be_visible(timeout=30000)
            expect(page.get_by_text("已核查工具事实", exact=True)).to_be_visible()
            page.screenshot(path=str(output / "shopping-browser.png"), full_page=True)
            page.reload()
            page.wait_for_load_state("networkidle")
            expect(page.get_by_role("region", name="任务核查结果")).to_be_visible(timeout=10000)
            # Open the independently confirmed aftersale run created by the HTTP demo.
            evidence = json.loads((output / "protocol-evidence.json").read_text())
            session = evidence["aftersales"]["result"]["session_id"]
            page.get_by_role("button", name="打开会话 " + session, exact=True).click()
            expect(page.get_by_text("提案等待独立确认", exact=True)).to_be_visible(timeout=10000)
            page.screenshot(path=str(output / "aftersales-browser.png"), full_page=True)
            merchant = browser.new_page(viewport={"width": 1440, "height": 1000})
            merchant.on("pageerror", lambda error: errors.append(str(error)))
            merchant.goto(BASE + "/demo?role=merchant")
            merchant.wait_for_load_state("networkidle")
            merchant.get_by_label("账号", exact=True).fill("zhouning")
            merchant.get_by_label("密码", exact=True).fill("demo2026")
            merchant.get_by_role("button", name=re.compile("登录商家")).click()
            merchant.wait_for_load_state("networkidle")
            merchant.get_by_label("任务方向").select_option("merchant_ops")
            merchant.get_by_label("消息", exact=True).fill("为公开演示商品优化文案")
            merchant.get_by_role("button", name="发送消息", exact=True).click()
            expect(merchant.get_by_text("提案等待独立确认", exact=True)).to_be_visible(
                timeout=30000
            )
            expect(merchant.get_by_text("内容草稿（待人工核对）", exact=True)).to_be_visible()
            merchant.screenshot(path=str(output / "merchant-browser.png"), full_page=True)
            assert not errors, errors
        finally:
            for context in browser.contexts:
                try:
                    current = context.request.get(BASE + "/auth/session").json()
                    if current.get("authenticated"):
                        response = context.request.post(
                            BASE + "/auth/logout",
                            headers={"Origin": BASE, "X-CSRF-Token": current["csrf_token"]},
                        )
                        assert response.status == 204
                finally:
                    context.close()
            browser.close()
    (output / "browser-evidence.json").write_text(
        json.dumps(
            {
                "tier": "real-services",
                "model_quality": "unverified",
                "shopping": "passed",
                "reconnect": "passed",
                "aftersales_history": "passed",
                "merchant_draft": "passed",
                "page_errors": errors,
                "screenshots": [
                    "shopping-browser.png",
                    "aftersales-browser.png",
                    "merchant-browser.png",
                ],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print("Actual browser task cards, reconnect, source-run history, and merchant draft passed.")


if __name__ == "__main__":
    main()
