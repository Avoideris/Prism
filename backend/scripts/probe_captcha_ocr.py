"""验证码识别探针（§5.53）：ddddocr 到底认不认得目标站的验证码。

**为什么必须有这支脚本**：`captcha_ocr` 能返回一个字符串，不等于那个字符串是对的。
识别对不对**没有 oracle**——服务端只在登录时才判，而登录一次就把答案消耗掉了。
所以这里不假装能算"准确率"，它做的是三件能自动化的事：

1. 取图这条链路通不通（HTTP 状态、字节数、Content-Type、耗时）；
2. ddddocr 回的是什么（长度分布、空结果比例、耗时）；
3. **把图按「序号_识别结果.png」存下来**——人工翻 20 张就知道命中率，
   比任何自动统计都准，且能一眼看出是"字形太糊"还是"干扰线太重"。

这支脚本**不进沙箱**：直接 import httpx / ddddocr，跑在你自己的解释器里。
沙箱那条路（前置脚本里的 `captcha_ocr`）与它共用同一个 ddddocr 版本，
所以这里认不出来的，前置里也认不出来。

用法（本机 venv）::

    venv\\Scripts\\python.exe backend\\scripts\\probe_captcha_ocr.py
    venv\\Scripts\\python.exe backend\\scripts\\probe_captcha_ocr.py --times 30 --out shots_captcha
    venv\\Scripts\\python.exe backend\\scripts\\probe_captcha_ocr.py --url "http://host/captcha?uuid={uuid}"

退出码：取图或识别一次都没成功 → 1；否则 0（"认得对不对"不参与退出码，见上）。
"""
from __future__ import annotations

import argparse
import re
import statistics
import sys
import time
import uuid
from pathlib import Path

DEFAULT_URL = "http://118.31.53.69:8081/api/web/sys/auth/captcha?uuid={uuid}"


def build_url(template: str, token: str) -> str:
    """把 uuid 塞进模板。没写 {uuid} 占位符就按 query 追加，省得每次都要改模板。"""
    if "{uuid}" in template:
        return template.replace("{uuid}", token)
    sep = "&" if "?" in template else "?"
    return f"{template}{sep}uuid={token}"


def safe_name(text: str) -> str:
    """识别结果进文件名前先洗一遍：OCR 可能回出空白、斜杠、控制字符。"""
    cleaned = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", text or "")
    return cleaned or "空"


def main() -> int:
    ap = argparse.ArgumentParser(description="ddddocr 验证码识别探针")
    ap.add_argument("--url", default=DEFAULT_URL, help="验证码地址模板，可含 {uuid} 占位符")
    ap.add_argument("--times", type=int, default=20, help="抓取次数（默认 20）")
    ap.add_argument("--out", default="shots_captcha", help="图片落盘目录（默认 shots_captcha）")
    ap.add_argument("--timeout", type=float, default=10.0, help="单次 HTTP 超时秒数")
    args = ap.parse_args()

    try:
        import httpx
    except Exception as exc:  # noqa: BLE001
        print(f"✗ 没有 httpx：{exc}")
        return 1
    try:
        import ddddocr
    except Exception as exc:  # noqa: BLE001
        # 这里**不**降级成"只取图"：探针的结论是给"能不能用 ddddocr"做决定的，
        # 缺了识别那一半，跑出来的数据会被误读成"链路没问题所以方案可行"。
        print(f"✗ 没有 ddddocr：{exc}")
        print("  装法：venv\\Scripts\\python.exe -m pip install ddddocr "
              "-i https://pypi.tuna.tsinghua.edu.cn/simple")
        return 1

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    t0 = time.perf_counter()
    ocr = ddddocr.DdddOcr(show_ad=False)
    print(f"ddddocr 就绪（载模型 {(time.perf_counter() - t0) * 1000:.0f}ms）")
    print(f"目标：{args.url}")
    print(f"图片落盘：{out_dir.resolve()}\n")

    fetch_ms: list[float] = []
    ocr_ms: list[float] = []
    results: list[str] = []
    got = 0
    recognized = 0

    with httpx.Client(timeout=args.timeout, follow_redirects=False) as client:
        for i in range(1, args.times + 1):
            token = str(uuid.uuid4())
            url = build_url(args.url, token)
            try:
                t = time.perf_counter()
                resp = client.get(url)
                took = (time.perf_counter() - t) * 1000
            except Exception as exc:  # noqa: BLE001
                print(f"{i:>3}. ✗ 取图异常 {type(exc).__name__}: {exc}")
                continue
            if resp.status_code != 200:
                print(f"{i:>3}. ✗ HTTP {resp.status_code}（{len(resp.content)} 字节）")
                continue
            body = resp.content
            if not body:
                print(f"{i:>3}. ✗ 响应 0 字节")
                continue
            got += 1
            fetch_ms.append(took)

            try:
                t = time.perf_counter()
                text = ocr.classification(body)
                ocr_took = (time.perf_counter() - t) * 1000
            except Exception as exc:  # noqa: BLE001
                print(f"{i:>3}. ✗ 识别异常 {type(exc).__name__}: {exc}（图已存盘）")
                (out_dir / f"{i:02d}_识别异常.png").write_bytes(body)
                continue
            ocr_ms.append(ocr_took)
            if text:
                recognized += 1
            results.append(text)

            path = out_dir / f"{i:02d}_{safe_name(text)}.png"
            path.write_bytes(body)
            ctype = resp.headers.get("content-type", "?")
            print(
                f"{i:>3}. {text!r:<12} {len(text)} 位 · 图 {len(body)} 字节 {ctype} · "
                f"取图 {took:.0f}ms 识别 {ocr_took:.0f}ms · uuid {token[:8]}…"
            )

    print("\n—— 汇总 ——")
    print(f"取图成功 {got}/{args.times}；识别出非空结果 {recognized}/{got or 1}")
    if fetch_ms:
        print(f"取图耗时 中位 {statistics.median(fetch_ms):.0f}ms 最大 {max(fetch_ms):.0f}ms")
    if ocr_ms:
        print(f"识别耗时 中位 {statistics.median(ocr_ms):.0f}ms 最大 {max(ocr_ms):.0f}ms")
    if results:
        lengths: dict[int, int] = {}
        for r in results:
            lengths[len(r)] = lengths.get(len(r), 0) + 1
        spread = "，".join(f"{k} 位 × {v}" for k, v in sorted(lengths.items()))
        print(f"结果长度分布：{spread}")
        print(f"样例：{results[:8]}")

    print(
        "\n注意：以上**没有**准确率——服务端只在登录时判答案，一判就消耗掉了。\n"
        f"要看命中率，去 {out_dir} 里翻图：文件名后半段就是识别结果，肉眼比对最快。\n"
        "若命中率低于 ~90%，正确做法是给登录步骤加「失败重试」，而不是把单次识别当成必中。"
    )
    return 0 if (got and recognized) else 1


if __name__ == "__main__":
    sys.exit(main())
