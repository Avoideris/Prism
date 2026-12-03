"""UI slider steps have explicit geometry, recognition and success contracts."""

import json

import pytest

from app.services.ai_test_factory import normalize_case


def _ui_step(step):
    return normalize_case({
        "name": "login", "case_type": "ui", "url": "http://example.invalid/login",
        "ui_steps": [
            step,
            {"action": "expect_visible", "selector_type": "css", "selector": ".success"},
        ],
    })


def test_slider_steps_require_track_images_and_verifiable_outcome():
    common = {"action": "slide_gap", "selector": ".handle", "selector_type": "css",
              "slider": {"track_selector": ".track", "background_selector": ".bg",
                         "piece_selector": ".piece", "success_selector": ".verifybox",
                         "success_state": "hidden", "min_confidence": 0.6}}
    result, error = _ui_step(common)
    assert error is None
    parsed = json.loads(result["ui_steps"])[0]
    assert parsed["action"] == "slide_gap"
    assert parsed["slider"]["piece_selector"] == ".piece"

    configured = {**common, "slider": {**common["slider"], "refresh_selector": ".refresh", "max_refreshes": 2}}
    normalized, error = _ui_step(configured)
    assert error is None
    assert json.loads(normalized["ui_steps"])[0]["slider"]["max_refreshes"] == 2
    assert json.loads(normalized["ui_steps"])[0]["slider"]["refresh_selector"] == ".refresh"
    _, invalid_refresh = _ui_step({**common, "slider": {**common["slider"], "max_refreshes": 3}})
    assert "刷新" in (invalid_refresh or "")

    _, missing = _ui_step({**common, "slider": {**common["slider"], "background_selector": ""}})
    assert "背景" in (missing or "")
    _, invalid = _ui_step({**common, "slider": {**common["slider"], "min_confidence": 1.5}})
    assert "置信度" in (invalid or "")

    result, error = _ui_step({"action": "slide_drag", "selector": ".handle", "selector_type": "css",
                              "slider": {"track_selector": ".track", "success_selector": ".verifybox",
                                         "success_state": "hidden"}})
    assert error is None
    assert json.loads(result["ui_steps"])[0]["action"] == "slide_drag"


def test_gap_coordinate_aligns_the_piece_center_with_the_detected_center():
    from app.runner.slider import compute_gap_distance

    background = {"x": 501.0, "width": 360.0}
    piece = {"x": 502.0, "width": 54.0}
    handle = {"x": 502.0, "width": 30.0}
    track = {"x": 501.0, "width": 362.0}
    distance = compute_gap_distance(203, 310, background, piece, handle, track, offset_px=0)
    assert distance == pytest.approx(203 * 360 / 310 - 28, abs=0.01)


def test_two_gap_estimates_must_agree_before_dragging():
    from app.runner.slider import combine_gap_matches

    match = combine_gap_matches(edge_x=254, edge_score=0.154,
                                outline_x=256, outline_score=0.301)
    assert match["target_x"] == pytest.approx(255)
    assert match["confidence"] >= 0.6
    with pytest.raises(RuntimeError, match="不一致"):
        combine_gap_matches(edge_x=286, edge_score=0.387,
                            outline_x=256, outline_score=0.301)
    with pytest.raises(RuntimeError, match="不可靠"):
        combine_gap_matches(edge_x=254, edge_score=0.05,
                            outline_x=256, outline_score=0.301)


def test_low_confidence_does_not_start_mouse_drag(monkeypatch):
    from app.runner import slider

    class Locator:
        def __init__(self, box, visible=True):
            self.box = box
            self.visible = visible

        def bounding_box(self):
            return self.box

        def is_visible(self):
            return self.visible

        def wait_for(self, *, state, timeout):
            assert state == "visible" and timeout > 0

    class Mouse:
        def __init__(self):
            self.events = []

        def move(self, *args, **kwargs):
            self.events.append("move")

        def down(self):
            self.events.append("down")

        def up(self):
            self.events.append("up")

    class Page:
        def __init__(self):
            self.mouse = Mouse()
            self.locators = {
                ".handle": Locator({"x": 502.0, "y": 379.0, "width": 30.0, "height": 30.0}),
                ".track": Locator({"x": 501.0, "y": 378.0, "width": 362.0, "height": 32.0}),
                ".bg": Locator({"x": 501.0, "y": 194.0, "width": 360.0, "height": 180.0}),
                ".piece": Locator({"x": 502.0, "y": 194.0, "width": 54.0, "height": 180.0}),
                ".verifybox": Locator({"x": 490.0, "y": 142.0, "width": 380.0, "height": 279.0}),
            }

        def locator(self, selector):
            return self.locators[selector]

    page = Page()
    monkeypatch.setattr(slider, "_match_gap", lambda *_args: {"target_x": 203, "confidence": 0.09, "image_width": 310})
    step = {"action": "slide_gap", "slider": {"track_selector": ".track", "background_selector": ".bg",
              "piece_selector": ".piece", "success_selector": ".verifybox", "success_state": "hidden",
              "min_confidence": 0.6, "offset_px": 0}}
    with pytest.raises(RuntimeError, match="置信度"):
        slider.perform_slider(page, step, ".handle", timeout_ms=1000)
    assert "down" not in page.mouse.events


@pytest.mark.parametrize("solved", [True, False])
def test_refresh_retries_matching_but_never_retries_a_failed_drag(monkeypatch, solved):
    from app.runner import slider

    class Locator:
        def __init__(self, box=None, *, source="", visible=True):
            self.box, self.source, self.visible, self.clicks = box, source, visible, 0

        def bounding_box(self):
            return self.box

        def get_attribute(self, name):
            assert name == "src"
            return self.source

        def is_visible(self):
            return self.visible

        def wait_for(self, *, state, timeout):
            if state == "hidden" and self.visible:
                raise TimeoutError("verification still visible")
            assert timeout > 0

    class Mouse:
        def __init__(self, challenge):
            self.challenge, self.events = challenge, []

        def move(self, *_args, **_kwargs):
            self.events.append("move")

        def down(self):
            self.events.append("down")

        def up(self):
            self.events.append("up")
            if solved:
                self.challenge.visible = False

    class Page:
        def __init__(self):
            challenge = Locator({"x": 490.0, "width": 380.0})
            self.mouse = Mouse(challenge)
            self.locators = {
                ".handle": Locator({"x": 502.0, "y": 379.0, "width": 30.0, "height": 30.0}),
                ".track": Locator({"x": 501.0, "y": 378.0, "width": 362.0, "height": 32.0}),
                ".bg": Locator({"x": 501.0, "y": 194.0, "width": 360.0, "height": 180.0}, source="first"),
                ".piece": Locator({"x": 502.0, "y": 194.0, "width": 54.0, "height": 180.0}),
                ".verifybox": challenge,
                ".refresh": Locator(),
            }

        def locator(self, selector):
            return self.locators[selector]

        def wait_for_timeout(self, *_args):
            pass

    page = Page()

    def refresh():
        page.locators[".refresh"].clicks += 1
        page.locators[".bg"].source = "second"

    page.locators[".refresh"].click = refresh
    attempts = iter([slider.SliderMatchError("滑动缺口的边缘与轮廓定位不一致"),
                     {"target_x": 203, "confidence": 0.8, "image_width": 310}])
    def match(*_args):
        outcome = next(attempts)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(slider, "_match_gap", match)
    step = {"action": "slide_gap", "slider": {
        "track_selector": ".track", "background_selector": ".bg", "piece_selector": ".piece",
        "success_selector": ".verifybox", "success_state": "hidden", "min_confidence": 0.6,
        "refresh_selector": ".refresh", "max_refreshes": 2,
    }}
    if solved:
        assert slider.perform_slider(page, step, ".handle", timeout_ms=1000)["status"] == "passed"
    else:
        with pytest.raises(RuntimeError, match="没有检测到滑块验证通过"):
            slider.perform_slider(page, step, ".handle", timeout_ms=1000)
    assert page.locators[".refresh"].clicks == 1
    assert page.mouse.events.count("down") == 1


@pytest.mark.parametrize("solved", [True, False])
def test_drag_only_requires_verification_to_disappear(solved):
    from app.runner.slider import perform_slider

    class Locator:
        def __init__(self, box, visible=True):
            self.box, self.visible = box, visible

        def bounding_box(self):
            return self.box

        def is_visible(self):
            return self.visible

        def wait_for(self, *, state, timeout):
            if state == "hidden" and self.visible:
                raise TimeoutError("verification still visible")
            assert timeout > 0

    class Mouse:
        def __init__(self, challenge):
            self.challenge, self.events = challenge, []

        def move(self, x, y, **kwargs):
            self.events.append(("move", x, y))

        def down(self):
            self.events.append(("down",))

        def up(self):
            self.events.append(("up",))
            if solved:
                self.challenge.visible = False

    class Page:
        def __init__(self):
            challenge = Locator({"x": 490.0, "width": 380.0})
            self.mouse = Mouse(challenge)
            self.locators = {
                ".handle": Locator({"x": 502.0, "y": 379.0, "width": 30.0, "height": 30.0}),
                ".track": Locator({"x": 501.0, "y": 378.0, "width": 362.0, "height": 32.0}),
                ".verifybox": challenge,
            }

        def locator(self, selector):
            return self.locators[selector]

    page = Page()
    step = {"action": "slide_drag", "slider": {"track_selector": ".track",
              "success_selector": ".verifybox", "success_state": "hidden"}}
    if solved:
        result = perform_slider(page, step, ".handle", timeout_ms=1000)
        assert result["status"] == "passed"
        assert result["distance_css"] == 331
    else:
        with pytest.raises(RuntimeError, match="没有检测到"):
            perform_slider(page, step, ".handle", timeout_ms=1000)
    assert [evt[0] for evt in page.mouse.events].count("down") == 1
    assert [evt[0] for evt in page.mouse.events].count("up") == 1
    out_of_track = Page()
    shifted = {**step, "slider": {**step["slider"], "offset_px": 10}}
    with pytest.raises(RuntimeError, match="轨道范围"):
        perform_slider(out_of_track, shifted, ".handle", timeout_ms=1000)
    assert "down" not in [evt[0] for evt in out_of_track.mouse.events]


def test_real_playwright_drag_makes_the_verification_box_disappear():
    from playwright.sync_api import sync_playwright
    from app.runner.slider import perform_slider

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 500, "height": 320})
            page.set_content("""<style>
              .track {position:absolute;left:30px;top:100px;width:300px;height:34px;background:#ddd}
              .handle {position:absolute;left:0;top:0;width:30px;height:30px;background:#333}
              .challenge {position:absolute;top:160px}
              </style><div class=track><div class=handle></div></div><div class=challenge>waiting</div>
              <script>
              let start = null;
              document.querySelector('.handle').addEventListener('mousedown', e => start = e.clientX);
              document.addEventListener('mouseup', e => {
                if (start !== null && e.clientX - start >= 240) document.querySelector('.challenge').remove();
              });
              </script>""")
            result = perform_slider(page, {
                "action": "slide_drag", "slider": {
                    "track_selector": ".track", "success_selector": ".challenge", "success_state": "hidden",
                },
            }, ".handle", timeout_ms=3000)
            assert result["status"] == "passed"
            assert not page.locator(".challenge").is_visible()
        finally:
            browser.close()
