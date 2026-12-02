#!/usr/bin/env python3
"""Headless Chromium browser QA against live Uvicorn + NodeAgent + Vite preview.

Verifies desktop (1440x900) and mobile (375x812) viewports, light + dark themes,
WCAG AA contrast ratios, zero console/page errors, live WebSocket/SSE telemetry,
encrypted env masking/reveal, real 3-bot flows, and Poka-Yoke destructive modals.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
from playwright.sync_api import Page, expect, sync_playwright

REPO_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_DIR = REPO_ROOT / "frontend"
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures" / "bots"
PYTHON_BIN = sys.executable

# JS helper to compute WCAG 2.1 contrast ratios across visible text/button elements.
WCAG_AUDIT_JS = """
() => {
  const _canvas = document.createElement('canvas');
  _canvas.width = 1;
  _canvas.height = 1;
  const _ctx = _canvas.getContext('2d', { willReadFrequently: true });

  function parseColor(str) {
    if (!str || str === 'transparent') return { r: 0, g: 0, b: 0, a: 0 };
    _ctx.clearRect(0, 0, 1, 1);
    _ctx.fillStyle = '#000000';
    _ctx.fillStyle = str;
    _ctx.clearRect(0, 0, 1, 1);
    _ctx.fillRect(0, 0, 1, 1);
    const d = _ctx.getImageData(0, 0, 1, 1).data;
    return { r: d[0], g: d[1], b: d[2], a: d[3] / 255 };
  }
  function blend(fg, bg) {
    const a = fg.a;
    return {
      r: fg.r * a + bg.r * (1 - a),
      g: fg.g * a + bg.g * (1 - a),
      b: fg.b * a + bg.b * (1 - a),
      a: 1,
    };
  }
  function relLum(c) {
    const f = (v) => {
      const s = v / 255;
      return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
    };
    return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b);
  }
  function contrastRatio(c1, c2) {
    const l1 = relLum(c1);
    const l2 = relLum(c2);
    const hi = Math.max(l1, l2);
    const lo = Math.min(l1, l2);
    return (hi + 0.05) / (lo + 0.05);
  }
  function effectiveBg(el) {
    const chain = [];
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const c = parseColor(getComputedStyle(cur).backgroundColor);
      if (c && c.a > 0) chain.push(c);
      cur = cur.parentElement;
    }
    const rootBg = parseColor(getComputedStyle(document.body).backgroundColor) || { r: 255, g: 255, b: 255, a: 1 };
    let acc = rootBg;
    for (let i = chain.length - 1; i >= 0; i--) {
      acc = blend(chain[i], acc);
    }
    return acc;
  }

  const selectors = 'h1, h2, h3, button, a, label, [data-status], p, td, th';
  const els = Array.from(document.querySelectorAll(selectors));
  const failures = [];
  let checked = 0;
  let minRatio = 99;

  for (const el of els) {
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) continue;
    const style = getComputedStyle(el);
    if (style.visibility === 'hidden' || style.display === 'none') continue;
    if (el.classList.contains('sr-only')) continue;
    const text = (el.innerText || '').trim();
    if (!text) continue;

    const fg = parseColor(style.color);
    if (!fg || fg.a === 0) continue;
    const bg = effectiveBg(el);
    const fgResolved = fg.a < 1 ? blend(fg, bg) : fg;
    const ratio = contrastRatio(fgResolved, bg);
    const fontSize = parseFloat(style.fontSize) || 14;
    const fontWeight = parseInt(style.fontWeight, 10) || 400;
    const isLarge = fontSize >= 24 || (fontSize >= 18.66 && fontWeight >= 700);
    const threshold = isLarge ? 3.0 : 4.5;

    checked += 1;
    if (ratio < minRatio) minRatio = ratio;
    if (ratio < threshold) {
      failures.push({
        tag: el.tagName.toLowerCase(),
        text: text.slice(0, 50),
        ratio: Number(ratio.toFixed(2)),
        threshold,
        fg: style.color,
        bg: `rgb(${Math.round(bg.r)}, ${Math.round(bg.g)}, ${Math.round(bg.b)})`,
      });
    }
  }

  const hScroll = document.documentElement.scrollWidth > window.innerWidth + 1;
  const hasSkipLink = Boolean(document.querySelector('a[href="#main-content"]'));
  const hasMain = Boolean(document.querySelector('main#main-content'));
  const hasHeader = Boolean(document.querySelector('header'));
  const positiveTabIndex = document.querySelectorAll('[tabindex]:not([tabindex="0"]):not([tabindex="-1"])').length;

  const missingAccNames = [];
  for (const ctrl of document.querySelectorAll('button, a[href]')) {
    const rect = ctrl.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) continue;
    const st = getComputedStyle(ctrl);
    if (st.visibility === 'hidden' || st.display === 'none') continue;
    if (ctrl.classList.contains('sr-only')) continue;
    const label = (ctrl.innerText || ctrl.getAttribute('aria-label') || ctrl.getAttribute('title') || '').trim();
    if (!label) {
      missingAccNames.push(ctrl.outerHTML.slice(0, 120));
    }
  }

  return {
    checked,
    minRatio: Number(minRatio.toFixed(2)),
    failures,
    horizontalOverflow: hScroll,
    scrollWidth: document.documentElement.scrollWidth,
    innerWidth: window.innerWidth,
    hasSkipLink,
    hasMain,
    hasHeader,
    positiveTabIndex,
    missingAccNames,
  };
}
"""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_http_ok(url: str, *, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            r = httpx.get(url, timeout=2.0)
            if r.status_code < 400:
                return
        except Exception as exc:  # noqa: BLE001
            last_err = exc
        time.sleep(0.2)
    raise RuntimeError(f"Timed out waiting for {url} (last_err={last_err})")


def _terminate_pg(proc: subprocess.Popen[str] | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        proc.wait(timeout=5)
    except (ProcessLookupError, subprocess.TimeoutExpired):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        with contextlib.suppress(Exception):
            proc.wait(timeout=3)


def _assert_a11y_and_contrast(page: Page, *, label: str) -> dict[str, Any]:
    audit = page.evaluate(WCAG_AUDIT_JS)
    assert not audit["horizontalOverflow"], (
        f"[{label}] Horizontal overflow detected: scrollWidth={audit['scrollWidth']} > innerWidth={audit['innerWidth']}"
    )
    assert audit["hasMain"], f"[{label}] Missing <main id='main-content'> landmark"
    assert audit["hasHeader"], f"[{label}] Missing <header> landmark"
    assert audit["positiveTabIndex"] == 0, f"[{label}] Positive tabindex values found"
    assert not audit["missingAccNames"], (
        f"[{label}] Interactive controls missing accessible names: {audit['missingAccNames']}"
    )
    assert audit["checked"] > 0, f"[{label}] No visible elements checked"
    assert not audit["failures"], f"[{label}] WCAG AA contrast failures: {audit['failures']}"
    return audit


def run_browser_qa(work_dir: Path, *, screenshots_dir: Path | None = None) -> dict[str, Any]:
    """Spin up live backend + worker + Vite preview and run full Playwright QA."""
    if not (FRONTEND_DIR / "dist" / "index.html").exists():
        raise RuntimeError("frontend/dist missing; run `cd frontend && npm run build` first.")

    api_port = _free_port()
    worker_health_port = _free_port()
    preview_port = _free_port()

    api_url = f"http://127.0.0.1:{api_port}"
    ui_url = f"http://127.0.0.1:{preview_port}"

    jwt_secret = secrets.token_urlsafe(40)
    master_key = secrets.token_urlsafe(40)
    fed_token = secrets.token_urlsafe(32)

    backend_env = os.environ.copy()
    backend_env.update(
        {
            "APP_ENV": "test",
            "HOST": "127.0.0.1",
            "PORT": str(api_port),
            "DATABASE_URL": f"sqlite+aiosqlite:///{work_dir / 'browser_qa.db'}",
            "REDIS_URL": "",
            "JWT_SECRET": jwt_secret,
            "MASTER_KEY": master_key,
            "FEDERATION_TOKEN": fed_token,
            "CORS_ORIGINS": f"{ui_url},http://localhost:{preview_port},{api_url}",
            "COOKIE_SECURE": "false",
            "DATA_DIR": str(work_dir / "data"),
            "WORKSPACES_DIR": str(work_dir / "workspaces"),
            "METRICS_SAMPLE_INTERVAL_SECONDS": "1",
            "NODE_HEARTBEAT_TIMEOUT_SECONDS": "15",
            "SANDBOX_MODE": "subprocess",
            "PYTHONPATH": str(REPO_ROOT),
        }
    )

    worker_env = os.environ.copy()
    worker_env.update(
        {
            "CONTROL_PLANE_URL": api_url,
            "FEDERATION_TOKEN": fed_token,
            "NODE_NAME": "browser-qa-worker",
            "NODE_REGION": "local-qa",
            "NODE_PROVIDER": "local-process",
            "NODE_MAX_BOTS": "5",
            "NODE_HEALTH_PORT": str(worker_health_port),
            "NODE_HEARTBEAT_INTERVAL_SECONDS": "1",
            "NODE_POLL_INTERVAL_SECONDS": "0.5",
            "WORKSPACES_DIR": str(work_dir / "worker_ws"),
            "PYTHONPATH": str(REPO_ROOT),
        }
    )

    preview_env = os.environ.copy()
    preview_env.update({"VITE_PROXY_TARGET": api_url})

    backend_log = (work_dir / "backend.log").open("w", encoding="utf-8")
    worker_log = (work_dir / "worker.log").open("w", encoding="utf-8")
    preview_log = (work_dir / "preview.log").open("w", encoding="utf-8")

    backend_proc: subprocess.Popen[str] | None = None
    worker_proc: subprocess.Popen[str] | None = None
    preview_proc: subprocess.Popen[str] | None = None

    console_errors: list[str] = []
    page_errors: list[str] = []
    server_5xx: list[str] = []

    try:
        backend_proc = subprocess.Popen(
            [
                PYTHON_BIN,
                "-m",
                "uvicorn",
                "backend.app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(api_port),
                "--log-level",
                "warning",
            ],
            cwd=str(REPO_ROOT),
            env=backend_env,
            stdout=backend_log,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
        _wait_http_ok(f"{api_url}/health", timeout=20.0)

        worker_proc = subprocess.Popen(
            [PYTHON_BIN, "-m", "worker.node_agent"],
            cwd=str(REPO_ROOT),
            env=worker_env,
            stdout=worker_log,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
        _wait_http_ok(f"http://127.0.0.1:{worker_health_port}/health", timeout=15.0)

        preview_proc = subprocess.Popen(
            [
                "npx",
                "vite",
                "preview",
                "--host",
                "127.0.0.1",
                "--port",
                str(preview_port),
                "--strictPort",
            ],
            cwd=str(FRONTEND_DIR),
            env=preview_env,
            stdout=preview_log,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
        _wait_http_ok(ui_url, timeout=15.0)

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            page = context.new_page()

            def _attach_listeners(pg: Page) -> None:
                pg.on(
                    "console",
                    lambda msg: console_errors.append(msg.text)
                    if msg.type == "error"
                    else None,
                )
                pg.on("pageerror", lambda err: page_errors.append(str(err)))
                pg.on(
                    "response",
                    lambda resp: server_5xx.append(f"{resp.status} {resp.url}")
                    if resp.status >= 500
                    else None,
                )

            _attach_listeners(page)

            # 1. Initial Bootstrap Admin registration
            page.goto(ui_url, wait_until="networkidle")
            expect(page.get_by_role("heading", name="Create Initial Admin")).to_be_visible()
            page.locator("#auth-username").fill("qa_admin")
            page.locator("#auth-password").fill("QaAdminPass!2026")
            page.get_by_role("button", name="Create Admin Account").click()

            # 2. Verify 3 core cognitive overview headings & live stream telemetry
            expect(page.get_by_role("heading", name="Are My Bots Up?")).to_be_visible()
            expect(page.get_by_role("heading", name="How Healthy Are My Servers?")).to_be_visible()
            expect(page.get_by_role("heading", name="What Needs Attention Now?")).to_be_visible()

            expect(page.get_by_text("WS Live")).to_be_visible(timeout=10000)
            expect(page.get_by_text("browser-qa-worker")).to_be_visible(timeout=10000)

            desktop_light_audit = _assert_a11y_and_contrast(page, label="desktop-1440-light")
            assert desktop_light_audit["hasSkipLink"], "Authenticated view missing skip link"

            # 3. Upload heartbeat_bot.ipynb via Import modal + test client preview + Env Var Mask/Reveal
            page.get_by_role("button", name="Import Notebook Bot").click()
            expect(page.get_by_role("heading", name="Import Notebook Bot")).to_be_visible()
            page.locator('input[name="notebookFile"]').set_input_files(
                str(FIXTURES_DIR / "heartbeat_bot.ipynb")
            )
            expect(page.get_by_text("Client Preview: 4 cells")).to_be_visible()
            page.get_by_role("button", name="Upload & Scan Bot").click()

            # BotDetailDrawer opens automatically on Cells & Versions tab
            expect(page.get_by_role("tab", name="Encrypted Env Vars")).to_be_visible(timeout=10000)
            page.get_by_role("tab", name="Encrypted Env Vars").click()

            page.locator("#env-key-input").fill("QA_UI_SECRET")
            page.locator("#env-val-input").fill("ui-vault-secret-9988")
            page.get_by_role("button", name="Encrypt & Save Secret").click()
            expect(page.get_by_text("QA_UI_SECRET")).to_be_visible(timeout=5000)
            expect(page.get_by_text("••••••••••••")).to_be_visible()
            page.get_by_role("button", name="Reveal").click()
            expect(page.get_by_text("ui-vault-secret-9988")).to_be_visible(timeout=5000)
            page.get_by_role("button", name="Hide").click()

            # Speed up heartbeat interval for live console check
            page.locator("#env-key-input").fill("BOT_HEARTBEAT_INTERVAL")
            page.locator("#env-val-input").fill("0.2")
            page.get_by_role("button", name="Encrypt & Save Secret").click()
            expect(page.get_by_text("BOT_HEARTBEAT_INTERVAL")).to_be_visible(timeout=5000)

            # Start heartbeat_bot & verify Online + Live Console WS logs
            page.get_by_role("tab", name="Control & Schedule").click()
            page.get_by_role("button", name="Start Bot").click()
            expect(page.locator("[data-status='online']").first).to_be_visible(timeout=10000)
            page.get_by_role("tab", name="Live Console").click()
            expect(page.get_by_text("heartbeat tick=", exact=False).first).to_be_visible(timeout=12000)

            # Exercise "Access & Telegram 10.5" tab (Everyone / Specific Users / Owner Only + BotFullInfo)
            page.get_by_role("tab", name="Access & Telegram 10.5").click()
            expect(page.get_by_role("heading", name="Who Can Use This Bot")).to_be_visible()
            expect(
                page.get_by_role("heading", name="Telegram Bot API 10.5 Controls (setMySettings)")
            ).to_be_visible()
            expect(page.get_by_text("Store TELEGRAM_BOT_TOKEN", exact=False)).to_be_visible(timeout=5000)

            specific_radio = page.get_by_role("radio", name=re.compile("Specific Users"))
            specific_radio.click()
            expect(specific_radio).to_have_attribute("aria-checked", "true")
            page.locator("#access-allowed-users").fill("123456789, @QaUser")
            page.locator("#access-blocked-users").fill("999888")
            page.locator("#access-denied-message").fill("Allowlisted QA users only.")
            page.get_by_role("button", name="Save Access Policy").click()
            expect(page.get_by_text("Access policy saved.", exact=False)).to_be_visible(timeout=5000)
            expect(page.locator("#access-allowed-users")).to_have_value("123456789, @qauser")

            owner_radio = page.get_by_role("radio", name=re.compile("Owner Only"))
            owner_radio.click()
            expect(owner_radio).to_have_attribute("aria-checked", "true")
            page.get_by_role("button", name="Save Access Policy").click()
            expect(page.get_by_text("Access policy saved.", exact=False)).to_be_visible(timeout=5000)

            everyone_radio = page.get_by_role("radio", name=re.compile("Everyone"))
            everyone_radio.click()
            expect(everyone_radio).to_have_attribute("aria-checked", "true")
            page.get_by_role("button", name="Save Access Policy").click()
            expect(page.get_by_text("Access policy saved.", exact=False)).to_be_visible(timeout=5000)

            desktop_access_audit = _assert_a11y_and_contrast(
                page, label="desktop-1440-light-access-tab"
            )

            # Verify interactive Telegram Bot API 10.5 setMySettings / BotFullInfo controls cleanly
            def _handle_tg_route(route: Any) -> None:
                req = route.request
                if req.url.endswith("/telegram/info"):
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps(
                            {
                                "configured": True,
                                "token_env_key": "TELEGRAM_BOT_TOKEN",
                                "bot_id": 105001,
                                "first_name": "QA 10.5 Bot",
                                "username": "qa_105_bot",
                                "active_usernames": ["qa_105_bot"],
                                "can_join_groups": True,
                                "can_read_all_group_messages": False,
                                "supports_inline_queries": False,
                                "inline_query_placeholder": None,
                                "needs_inline_query_location": False,
                                "has_topics_enabled": False,
                                "has_topic_sidebar": False,
                                "error": None,
                            }
                        ),
                    )
                    return
                if req.url.endswith("/telegram/settings"):
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps(
                            {
                                "configured": True,
                                "token_env_key": "TELEGRAM_BOT_TOKEN",
                                "bot_id": 105001,
                                "first_name": "QA 10.5 Bot",
                                "username": "qa_105_bot",
                                "active_usernames": ["qa_105_bot"],
                                "can_join_groups": True,
                                "can_read_all_group_messages": False,
                                "supports_inline_queries": False,
                                "inline_query_placeholder": None,
                                "needs_inline_query_location": False,
                                "has_topics_enabled": True,
                                "has_topic_sidebar": True,
                                "error": None,
                            }
                        ),
                    )
                    return
                route.continue_()

            page.route("**/api/bots/*/telegram/*", _handle_tg_route)
            page.get_by_role("tab", name="Control & Schedule").click()
            page.get_by_role("tab", name="Access & Telegram 10.5").click()
            expect(page.get_by_text("@qa_105_bot").first).to_be_visible(timeout=5000)
            page.get_by_label("Private chat forum topics").check()
            page.get_by_label("Show topic sidebar (requires topics)").check()
            page.locator("#tg-callback-mode").select_option("inline")
            page.get_by_role("button", name="Save to Telegram (Bot API 10.5)").click()
            expect(
                page.get_by_text("Telegram Bot API 10.5 settings updated live via setMySettings.")
            ).to_be_visible(timeout=5000)
            desktop_tg105_audit = _assert_a11y_and_contrast(
                page, label="desktop-1440-light-telegram-105-controls"
            )
            page.unroute("**/api/bots/*/telegram/*", _handle_tg_route)

            # Test Poka-Yoke Force Kill modal (button disabled until exact bot name typed)
            page.get_by_role("tab", name="Control & Schedule").click()
            page.get_by_role("button", name="Force Kill").click()
            expect(page.get_by_role("heading", name="Force Kill Bot Process")).to_be_visible()
            confirm_kill_btn = page.get_by_role("button", name="Force Kill Process")
            expect(confirm_kill_btn).to_be_disabled()
            page.locator('input[name="confirmPhrase"]').fill("wrong_name")
            expect(confirm_kill_btn).to_be_disabled()
            page.locator('input[name="confirmPhrase"]').fill("heartbeat_bot")
            expect(confirm_kill_btn).to_be_enabled()
            confirm_kill_btn.click()
            expect(page.get_by_text("Process force-killed cleanly (SIGKILL).")).to_be_visible(
                timeout=10000
            )
            page.get_by_role("button", name="Close heartbeat_bot").click()

            # 4. Upload crash_bot.ipynb & heavy_load_bot.ipynb, start crash_bot and verify Attention panel
            page.get_by_role("button", name="Import Notebook Bot").click()
            page.locator('input[name="notebookFile"]').set_input_files(
                str(FIXTURES_DIR / "crash_bot.ipynb")
            )
            page.get_by_role("button", name="Upload & Scan Bot").click()
            expect(page.get_by_role("tab", name="Control & Schedule")).to_be_visible(timeout=10000)
            page.get_by_role("tab", name="Control & Schedule").click()
            page.locator("#pol-max-restarts").fill("0")
            page.get_by_role("button", name="Save Policy & Limits").click()
            expect(page.get_by_text("Restart backoff and resource limits updated.")).to_be_visible(
                timeout=5000
            )
            page.get_by_role("button", name="Start Bot").click()
            page.get_by_role("button", name="Close crash_bot").click()

            # Wait for crash incident to appear in "What Needs Attention Now?"
            expect(page.get_by_text("crashed", exact=False).first).to_be_visible(timeout=15000)

            # Upload heavy_load_bot.ipynb too so all 3 real fixtures are hosted in UI
            page.get_by_role("button", name="Import Notebook Bot").click()
            page.locator('input[name="notebookFile"]').set_input_files(
                str(FIXTURES_DIR / "heavy_load_bot.ipynb")
            )
            page.get_by_role("button", name="Upload & Scan Bot").click()
            page.get_by_role("button", name="Close heavy_load_bot").click()

            # 5. Security & Audit Drawer + Master Key Rotation Poka-Yoke + Hash Chain Verify
            page.get_by_role("button", name="Security & Audit").click()
            expect(page.get_by_role("heading", name="Security, RBAC & Audit Trail")).to_be_visible()
            page.get_by_role("tab", name="Master Key Rotation").click()
            page.locator("#new-master-key").fill(secrets.token_urlsafe(36))
            page.get_by_role("button", name="Rotate Master Key").click()
            expect(page.get_by_role("heading", name="Confirm Master Key Rotation")).to_be_visible()
            rotate_confirm_btn = page.get_by_role(
                "dialog", name="Confirm Master Key Rotation"
            ).get_by_role("button", name="Rotate Master Key")
            expect(rotate_confirm_btn).to_be_disabled()
            page.locator('input[name="confirmPhrase"]').fill("ROTATE")
            expect(rotate_confirm_btn).to_be_enabled()
            rotate_confirm_btn.click()
            expect(page.get_by_text("Master key rotated to v", exact=False)).to_be_visible(
                timeout=10000
            )

            page.get_by_role("tab", name="Immutable Audit Log").click()
            page.get_by_role("button", name="Verify Hash Chain Integrity").click()
            expect(page.get_by_text("Verified", exact=False).first).to_be_visible(timeout=5000)
            page.get_by_role("button", name="Close Security, RBAC & Audit Trail").click()

            # Verify UTC timestamps render fresh relative ages (never shifted by local TZ offset)
            body_text = page.locator("main").inner_text()
            assert not re.search(r"Heartbeat\s+\d+h ago", body_text), (
                f"Timezone-shifted heartbeat age rendered on dashboard: {body_text}"
            )
            assert not re.search(r"crash_bot\s*·\s*\d+h ago", body_text), (
                f"Timezone-shifted incident age rendered on dashboard: {body_text}"
            )

            if screenshots_dir:
                screenshots_dir.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(screenshots_dir / "desktop_1440_light.png"), full_page=True)

            # 6. Toggle Dark Mode & re-verify WCAG AA contrast (wait for 150ms transition-colors to settle)
            page.get_by_role("button", name="Switch to dark mode").click()
            assert page.evaluate("document.documentElement.classList.contains('dark')")
            page.wait_for_timeout(350)
            desktop_dark_audit = _assert_a11y_and_contrast(page, label="desktop-1440-dark")
            if screenshots_dir:
                page.screenshot(path=str(screenshots_dir / "desktop_1440_dark.png"), full_page=True)

            # 7. Mobile 375x812 viewport check (dark + light)
            page.set_viewport_size({"width": 375, "height": 812})
            expect(page.get_by_role("heading", name="Are My Bots Up?")).to_be_visible()
            page.wait_for_timeout(100)
            mobile_dark_audit = _assert_a11y_and_contrast(page, label="mobile-375-dark")
            if screenshots_dir:
                page.screenshot(path=str(screenshots_dir / "mobile_375_dark.png"), full_page=True)

            page.get_by_role("button", name="Switch to light mode").click()
            assert not page.evaluate("document.documentElement.classList.contains('dark')")
            page.wait_for_timeout(350)
            mobile_light_audit = _assert_a11y_and_contrast(page, label="mobile-375-light")

            # Also verify "Access & Telegram 10.5" drawer tab on mobile 375x812 (zero overflow + WCAG AA)
            page.locator("article", has_text="heartbeat_bot").get_by_role(
                "button", name="Console & Control"
            ).click()
            page.get_by_role("tab", name="Access & Telegram 10.5").click()
            expect(page.get_by_role("heading", name="Who Can Use This Bot")).to_be_visible()
            expect(page.get_by_role("radio", name=re.compile("Specific Users"))).to_be_visible()
            mobile_access_audit = _assert_a11y_and_contrast(
                page, label="mobile-375-light-access-tab"
            )
            page.get_by_role("button", name="Close heartbeat_bot").click()

            if screenshots_dir:
                page.screenshot(path=str(screenshots_dir / "mobile_375_light.png"), full_page=True)

            browser.close()

        assert not console_errors, f"Browser console errors detected: {console_errors}"
        assert not page_errors, f"Browser uncaught page errors detected: {page_errors}"
        assert not server_5xx, f"HTTP 5xx responses detected: {server_5xx}"

        return {
            "status": "passed",
            "console_errors": 0,
            "page_errors": 0,
            "server_5xx": 0,
            "audits": {
                "desktop_light": desktop_light_audit,
                "desktop_access_tab": desktop_access_audit,
                "desktop_tg105_controls": desktop_tg105_audit,
                "desktop_dark": desktop_dark_audit,
                "mobile_dark": mobile_dark_audit,
                "mobile_light": mobile_light_audit,
                "mobile_access_tab": mobile_access_audit,
            },
        }
    finally:
        _terminate_pg(preview_proc)
        _terminate_pg(worker_proc)
        _terminate_pg(backend_proc)
        backend_log.close()
        worker_log.close()
        preview_log.close()


def test_browser_qa_desktop_and_mobile(tmp_path: Path) -> None:
    """Pytest entrypoint verifying desktop + mobile UI, WCAG AA contrast, and 0 console errors."""
    report = run_browser_qa(tmp_path)
    assert report["status"] == "passed"
    assert report["console_errors"] == 0
    assert report["page_errors"] == 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Run headless Chromium browser QA suite.")
    parser.add_argument(
        "--screenshots-dir",
        type=Path,
        default=None,
        help="Optional directory to write desktop/mobile screenshots.",
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="ipynb-browser-qa-") as tmp:
        report = run_browser_qa(Path(tmp), screenshots_dir=args.screenshots_dir)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
