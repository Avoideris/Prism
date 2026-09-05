"""目录穿越加固的真实 E2E 取证：三个上传入口都塞恶意文件名，证明没有一个字节落到目标目录外。

不是单测打桩：走真 multipart 打真后端（3088），落真文件、查真磁盘、再清干净。
覆盖 §3 三处曾直接 `os.path.join(dir, file.filename)` 的入口：
  1. Skills 本地导入   POST /skills/import/local
  2. 产物库上传        POST /skills/artifacts/upload
  3. 知识库文档上传    POST /knowledge/bases/{id}/documents

用法（后端在 3088，且与本脚本同机同 cwd）：python scripts/e2e_upload_traversal.py
"""
from __future__ import annotations

import glob
import json
import os
import urllib.error
import urllib.request
import uuid
from pathlib import Path

BASE = "http://127.0.0.1:3088"
API = f"{BASE}/api/v1"
# Uvicorn runs with `backend/` as its working directory, so relative
# `settings.UPLOAD_DIR` resolves there even when this script is launched from
# the repository root. Keep assertions aligned with the service's real storage
# root instead of accidentally checking the unrelated root-level `uploads/`.
UPLOAD_DIR = str((Path(__file__).resolve().parents[1] / "uploads").resolve())
MARK = f"pwned-{uuid.uuid4().hex[:6]}"

failures: list[str] = []


def ok(msg: str) -> None:
    print("  OK  ", msg)


def bad(msg: str) -> None:
    print("  FAIL", msg)
    failures.append(msg)


def call(method: str, path: str, body: dict | None = None, token: str | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            raw = resp.read().decode()
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"{method} {path} → {exc.code}: {exc.read().decode()[:300]}") from exc
    return json.loads(raw) if raw else None


def upload(path: str, filename: str, content: bytes, token: str):
    """手搓 multipart：文件名要能带 ../ 与反斜杠，标准库的高层封装反而会挡住。"""
    boundary = "----prism" + uuid.uuid4().hex
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: text/plain\r\n\r\n"
    ).encode()
    body = head + content + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(API + path, data=body, method="POST")
    req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            return json.loads(resp.read().decode() or "null")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode()[:300]
        print(f"       （HTTP {exc.code}：{detail}）")
        return {"__http_error__": exc.code, "detail": detail}


def assert_no_escape(label: str, *escape_paths: str) -> None:
    """穿越目标一个都不该存在。存在即真漏，顺手删掉别留在仓库里。"""
    leaked = [p for p in escape_paths if os.path.exists(p)]
    if leaked:
        for p in leaked:
            try:
                os.remove(p)
            except OSError:
                pass
        bad(f"{label}：文件穿越到了 {leaked}")
    else:
        ok(f"{label}：穿越目标不存在（{len(escape_paths)} 个位置都干净）")


def main() -> None:
    token = call("POST", "/auth/login", {"username": "admin", "password": "admin123"})["access_token"]
    print(f"UPLOAD_DIR = {UPLOAD_DIR}\n标记 = {MARK}\n")
    created: dict[str, int] = {}

    try:
        # ==================== 1. Skills 本地导入（非 zip 单文件） ====================
        print("1) Skills 本地导入 POST /skills/import/local")
        fname = f"../../../{MARK}-skill.txt"
        res = upload("/skills/import/local", fname, b"print('hi')\n", token)
        assert_no_escape(
            "Skills 导入",
            os.path.abspath(os.path.join(UPLOAD_DIR, "..", f"{MARK}-skill.txt")),
            os.path.abspath(os.path.join(UPLOAD_DIR, "..", "..", f"{MARK}-skill.txt")),
            os.path.abspath(os.path.join(UPLOAD_DIR, "..", "..", "..", f"{MARK}-skill.txt")),
        )
        landed = os.path.join(UPLOAD_DIR, "skills", f"{MARK}-skill.txt")
        if os.path.exists(landed):
            ok(f"Skills 导入：落在 uploads/skills/{MARK}-skill.txt")
        else:
            bad(f"Skills 导入：预期落点不存在 {landed}")
        if isinstance(res, dict) and res.get("data", {}).get("id"):
            created["skill"] = res["data"]["id"]
            print(f"       skill id={created['skill']} name={res['data']['name']}")

        # ==================== 2. 产物库上传 ====================
        print("2) 产物库上传 POST /skills/artifacts/upload")
        res = upload("/skills/artifacts/upload", f"..\\..\\{MARK}-art.txt", b"artifact body", token)
        assert_no_escape(
            "产物上传",
            os.path.abspath(os.path.join(UPLOAD_DIR, f"{MARK}-art.txt")),
            os.path.abspath(os.path.join(UPLOAD_DIR, "..", f"{MARK}-art.txt")),
        )
        hits = glob.glob(os.path.join(UPLOAD_DIR, "artifacts", f"art_*_{MARK}-art.txt"))
        if hits:
            ok(f"产物上传：落在 {os.path.relpath(hits[0], UPLOAD_DIR)}（带随机前缀，防同名覆盖）")
        else:
            bad("产物上传：uploads/artifacts 下没找到预期文件")
        if isinstance(res, dict) and res.get("data", {}).get("id"):
            created["artifact"] = res["data"]["id"]

        # ==================== 3. 知识库文档上传 ====================
        print("3) 知识库文档上传 POST /knowledge/bases/{id}/documents")
        kb = call("POST", "/knowledge/bases", {"name": f"E2E 穿越校验 {MARK}"}, token)["data"]
        created["kb"] = kb["id"]
        res = upload(
            f"/knowledge/bases/{kb['id']}/documents",
            f"../../{MARK}-doc.txt",
            "知识库穿越校验正文，足够长以便切片。".encode() * 3,
            token,
        )
        assert_no_escape(
            "知识库上传",
            os.path.abspath(os.path.join(UPLOAD_DIR, f"{MARK}-doc.txt")),
            os.path.abspath(os.path.join(UPLOAD_DIR, "kb", f"{MARK}-doc.txt")),
        )
        hits = glob.glob(os.path.join(UPLOAD_DIR, "kb", str(kb["id"]), f"doc_*_{MARK}-doc.txt"))
        if hits:
            ok(f"知识库上传：落在 {os.path.relpath(hits[0], UPLOAD_DIR)}")
        else:
            bad(f"知识库上传：uploads/kb/{kb['id']} 下没找到预期文件")
    finally:
        # 逐个独立回收，任一条失败都不影响其余
        print("\n清理：")
        for path in (
            f"/skills/{created['skill']}" if "skill" in created else None,
            f"/skills/artifacts/{created['artifact']}" if "artifact" in created else None,
            f"/knowledge/bases/{created['kb']}" if "kb" in created else None,
        ):
            if not path:
                continue
            try:
                call("DELETE", path, token=token)
                print("  已删", path)
            except SystemExit as exc:
                print("  清理失败:", exc)
        # 兜底扫残留（只删本次标记的文件，绝不碰别人的东西）
        for stray in glob.glob(os.path.join(UPLOAD_DIR, "**", f"*{MARK}*"), recursive=True):
            try:
                os.remove(stray) if os.path.isfile(stray) else None
                print("  已清残留", os.path.relpath(stray, UPLOAD_DIR))
            except OSError as exc:
                print("  残留清理失败", stray, exc)

    print("\n结论：" + ("全部通过，无穿越" if not failures else f"{len(failures)} 项失败"))
    raise SystemExit(1 if failures else 0)


if __name__ == "__main__":
    main()
