"""UI cases can execute validated inline selectors without an Element row."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from app.runner.ui_runner import run_ui_case
from app.services.ai_test_factory import normalize_case


@pytest.fixture()
def login_page():
    markup = b"""<!doctype html><html><body>
      <input id="username"><input id="password" type="password">
      <button id="submit" type="button">Log in</button>
      <div id="dashboard" hidden>Signed in</div>
      <script>
      if (document.cookie.includes('session=ok')) {
        document.querySelector('#dashboard').hidden = false;
      }
      document.querySelector('#submit').onclick = () => {
        document.cookie = 'session=ok; Path=/';
        document.querySelector('#dashboard').hidden = false;
      };
      </script></body></html>"""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(markup)))
            self.end_headers()
            self.wfile.write(markup)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/login"
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=3)


def test_fill_and_click_inline_selectors_can_complete_a_ui_case(login_page):
    case = {
        "id": 777,
        "name": "login with inline selectors",
        "url": login_page,
        "ui_steps": [
            {"name": "username", "action": "fill", "selector_type": "css", "selector": "#username", "value": "demo"},
            {"name": "password", "action": "fill", "selector_type": "css", "selector": "#password", "value": "${AI_LOGIN_PASSWORD}"},
            {"name": "submit", "action": "click", "selector_type": "css", "selector": "#submit"},
            {"name": "signed in", "action": "expect_visible", "selector_type": "css", "selector": "#dashboard"},
        ],
    }
    result = run_ui_case(case, elements={}, variables={"AI_LOGIN_PASSWORD": "sample-secret"}, timeout_ms=3000)
    assert result.status == "passed", result.steps[0].error
    assert [step.status for step in result.steps] == ["passed"] * 4
    assert "sample-secret" not in repr(result)


def test_click_without_element_or_inline_selector_still_fails(login_page):
    result = run_ui_case({
        "id": 778, "name": "missing locator", "url": login_page,
        "ui_steps": [{"name": "submit", "action": "click", "value": ""}],
    }, elements={}, timeout_ms=2000)
    assert result.status == "failed"
    assert "未引用有效元素定位器" in (result.steps[0].error or "")


def test_reload_keeps_the_authenticated_browser_session(login_page):
    result = run_ui_case({
        "id": 779, "name": "auth survives refresh", "url": login_page,
        "ui_steps": [
            {"name": "login", "action": "click", "selector_type": "css", "selector": "#submit", "value": ""},
            {"name": "reload", "action": "reload", "value": ""},
            {"name": "still signed in", "action": "expect_visible", "selector_type": "css",
             "selector": "#dashboard", "value": ""},
        ],
    }, elements={}, timeout_ms=3000)
    assert result.status == "passed", [step.error for step in result.steps]
    assert [step.action for step in result.steps] == ["click", "reload", "expect_visible"]


def test_generated_reload_step_remains_executable(login_page):
    normalized, error = normalize_case({
        "name": "refresh", "case_type": "ui", "url": login_page,
        "ui_steps": [
            {"action": "reload", "value": ""},
            {"action": "expect_visible", "selector_type": "css", "selector": "#dashboard"},
        ],
    })
    assert error is None
    assert '"action":"reload"' in normalized["ui_steps"]
