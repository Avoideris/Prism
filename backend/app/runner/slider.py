"""Bounded Playwright slider gestures with optional in-memory image matching."""

import base64
from io import BytesIO
import math
import threading
import time
from typing import Any


_engines = threading.local()


class SliderMatchError(RuntimeError):
    """Image matching failed before any mouse input; refreshing is safe."""


def combine_gap_matches(*, edge_x: float, edge_score: float,
                        outline_x: float, outline_score: float) -> dict[str, float]:
    """Require independent location agreement; score is heuristic, not a probability."""
    if not all(math.isfinite(value) for value in (edge_x, edge_score, outline_x, outline_score)):
        raise SliderMatchError("滑动缺口识别结果不可靠")
    if abs(edge_x - outline_x) > 4:
        raise SliderMatchError("滑动缺口的边缘与轮廓定位不一致")
    if edge_score < 0.12 or outline_score < 0.30:
        raise SliderMatchError("滑动缺口识别结果不可靠")
    return {"target_x": (edge_x + outline_x) / 2,
            "confidence": min(1.0, 0.4 + (edge_score + outline_score) / 2)}


def _alpha_outline_match(piece_bytes: bytes, background_bytes: bytes) -> tuple[float, float] | None:
    import cv2
    import numpy as np
    from PIL import Image

    with Image.open(BytesIO(piece_bytes)) as image:
        if "A" not in image.getbands():
            return None
        alpha = np.asarray(image.getchannel("A"))
    ys, xs = np.where(alpha > 32)
    if len(xs) < 100 or alpha.min() > 32:
        return None
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    silhouette = cv2.Canny(alpha[y0:y1, x0:x1], 50, 150)
    if not silhouette.any():
        return None
    with Image.open(BytesIO(background_bytes)) as image:
        rgb = np.asarray(image.convert("RGB"))
    border = cv2.inRange(cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV), (0, 0, 180), (179, 100, 255))
    if border.shape[0] < silhouette.shape[0] or border.shape[1] < silhouette.shape[1]:
        return None
    _, score, _, (x, _y) = cv2.minMaxLoc(cv2.matchTemplate(border, silhouette, cv2.TM_CCOEFF_NORMED))
    return x + (x1 - x0) / 2, float(score)


def _image_bytes(locator: Any) -> bytes:
    source = locator.get_attribute("src") or ""
    if source.startswith("data:image/") and ";base64," in source:
        return base64.b64decode(source.split(",", 1)[1], validate=True)
    return locator.screenshot()


def _match_gap(piece: Any, background: Any) -> dict[str, float]:
    try:
        import ddddocr
        from PIL import Image
    except ImportError as exc:
        raise RuntimeError("未安装 ddddocr，无法识别滑动缺口") from exc
    if not hasattr(_engines, "slider"):
        _engines.slider = ddddocr.DdddOcr(ocr=False, det=False, show_ad=False)
    bg_bytes = _image_bytes(background)
    with Image.open(BytesIO(bg_bytes)) as image:
        image_width = image.width
    piece_bytes = _image_bytes(piece)
    outline = _alpha_outline_match(piece_bytes, bg_bytes)
    if outline is None:
        match = _engines.slider.slide_match(piece_bytes, bg_bytes, simple_target=True)
        return {"target_x": float(match["target_x"]),
                "confidence": float(match.get("confidence") or 0),
                "image_width": float(image_width)}
    match = _engines.slider.slide_match(piece_bytes, bg_bytes, simple_target=False)
    combined = combine_gap_matches(edge_x=float(match["target_x"]),
                                   edge_score=float(match.get("confidence") or 0),
                                   outline_x=outline[0], outline_score=outline[1])
    return {**combined, "image_width": float(image_width)}


def compute_gap_distance(
    target_x: float, image_width: float,
    background: dict, piece: dict, handle: dict, track: dict, *, offset_px: float = 0,
) -> float:
    if image_width <= 0 or not 0 <= target_x <= image_width:
        raise RuntimeError("缺口坐标不在背景图范围内")
    distance = (target_x * background["width"] / image_width
                + background["x"] - (piece["x"] + piece["width"] / 2) + offset_px)
    _check_track_distance(distance, handle, track)
    return distance


def _check_track_distance(distance: float, handle: dict, track: dict) -> None:
    origin = handle["x"] + handle["width"] / 2
    minimum = track["x"] + handle["width"] / 2 - origin
    maximum = track["x"] + track["width"] - handle["width"] / 2 - origin
    if not minimum <= distance <= maximum:
        raise RuntimeError("识别的滑动距离超出轨道范围")


def _refresh_captcha(page: Any, selector: str, background: Any, timeout_ms: int) -> None:
    previous_src = background.get_attribute("src") or ""
    previous_image = _image_bytes(background) if not previous_src else b""
    page.locator(selector).click()
    deadline = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < deadline:
        current_src = background.get_attribute("src") or ""
        if (previous_src and current_src and current_src != previous_src) or (
            not previous_src and _image_bytes(background) != previous_image
        ):
            return
        page.wait_for_timeout(100)
    raise RuntimeError("刷新验证码后图片未变化，已停止重试")


def perform_slider(page: Any, step: dict, handle_selector: str, *, timeout_ms: int) -> dict:
    config = step.get("slider") or {}
    if not handle_selector:
        raise RuntimeError("滑块步骤没有手柄定位器")
    success = page.locator(config["success_selector"])
    state = config.get("success_state", "hidden")
    if success.is_visible() == (state == "visible"):
        raise RuntimeError("滑块验证状态不明确，无法确认本次拖动有效")
    handle = page.locator(handle_selector)
    track = page.locator(config["track_selector"])
    handle.wait_for(state="visible", timeout=timeout_ms)
    track.wait_for(state="visible", timeout=timeout_ms)
    handle_box = handle.bounding_box()
    track_box = track.bounding_box()
    if not handle_box or not track_box:
        raise RuntimeError("滑块手柄或轨道不可见")
    offset = float(config.get("offset_px", 0))
    match = None
    if step["action"] == "slide_gap":
        refreshes = config.get("max_refreshes", 0)
        if isinstance(refreshes, bool) or not isinstance(refreshes, int) or not 0 <= refreshes <= 2:
            raise RuntimeError("滑块最多刷新次数必须在 0~2 之间")
        background = page.locator(config["background_selector"])
        piece = page.locator(config["piece_selector"])
        for attempt in range(refreshes + 1):
            background.wait_for(state="visible", timeout=timeout_ms)
            piece.wait_for(state="visible", timeout=timeout_ms)
            background_box, piece_box = background.bounding_box(), piece.bounding_box()
            if not background_box or not piece_box:
                raise RuntimeError("拼图块或背景图不可见")
            try:
                match = _match_gap(piece, background)
                if match["confidence"] < float(config.get("min_confidence", 0.6)):
                    raise SliderMatchError(f"滑动缺口识别置信度过低（{match['confidence']:.2f}）")
            except SliderMatchError:
                if attempt == refreshes:
                    raise
                refresh_selector = config.get("refresh_selector")
                if not refresh_selector:
                    raise RuntimeError("滑块验证码未配置刷新按钮，无法重新识别")
                _refresh_captcha(page, refresh_selector, background, timeout_ms)
                continue
            distance = compute_gap_distance(
                match["target_x"], match["image_width"], background_box,
                piece_box, handle_box, track_box, offset_px=offset,
            )
            break
    else:
        distance = track_box["x"] + track_box["width"] - handle_box["x"] - handle_box["width"] + offset
        _check_track_distance(distance, handle_box, track_box)

    x = handle_box["x"] + handle_box["width"] / 2
    y = handle_box["y"] + handle_box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    try:
        page.mouse.move(x + distance, y, steps=30)
    finally:
        page.mouse.up()
    try:
        success.wait_for(state=state, timeout=timeout_ms)
    except Exception as exc:
        raise RuntimeError("拖动后没有检测到滑块验证通过") from exc
    return {"type": "slider_verified", "status": "passed",
            "distance_css": round(distance, 1),
            "confidence": round(match["confidence"], 3) if match else None}
