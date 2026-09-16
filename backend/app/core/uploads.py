"""上传限制的**共享助手**（有界内存 / 有界落盘）。

四个上传入口（AI 对话、知识库文档、技能产物、技能包安装）共用这里。此前 `ai/uploads.py`
自己手写了一份流式限流循环，与 `read_upload_limited` 并列成两份实现——两份一起改才不会
漂移，而"漏改一份"的后果是某个入口的上限形同虚设且没有任何报错。现在两条路都在这里：

- `read_upload_limited`：把内容读进内存（调用方要解析正文，如知识库文档、技能包）。
- `copy_upload_limited`：直接流式落盘（调用方只要文件，如 AI 对话附件）。

两者都**边读边判**，绝不"先读满再判"——那等于没有限制。
"""
from __future__ import annotations

import os

from fastapi import UploadFile


class UploadTooLargeError(ValueError):
    """上传超过配置的字节上限。

    与 `ValueError` 的关系是有意的：调用方既能按语义捕获它、给出"文件超过限制
    （最大 NMB）"这种可读话术，也不必为一个纯校验失败引入新的异常族。
    """


async def read_upload_limited(
    file: UploadFile, max_bytes: int, *, chunk_size: int = 1024 * 1024
) -> bytes:
    """读上传内容，**绝不**消费超过 ``max_bytes`` 字节。

    超限时立刻抛错并丢弃已读部分——不会把剩余内容继续读进来再判断
    （那是"限制"最常见的假实现：内存已经吃满了才报错）。
    """
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(chunk_size)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise UploadTooLargeError(f"upload exceeds {max_bytes} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


async def copy_upload_limited(
    file: UploadFile,
    dest_path: str | os.PathLike[str],
    max_bytes: int,
    *,
    chunk_size: int = 1024 * 1024,
) -> int:
    """把上传**流式**写到 ``dest_path``，返回写入字节数；超限即停并删掉半成品。

    与 :func:`read_upload_limited` 是一对：那个把内容读进内存，这个直接落盘。
    落盘这条路**必须**在出错时删掉半成品——留在盘上的是一个"看起来上传成功"的残缺文件，
    比直接失败更难查（用户会以为传上去了）。

    `except BaseException` 是有意的：超限、读写出错、以及任务被取消（`CancelledError`）
    都不能留下半成品。清理失败也不掩盖原异常——原异常才是用户要看的原因。
    """
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    written = 0
    try:
        with open(dest_path, "wb") as f:
            while True:
                chunk = await file.read(chunk_size)
                if not chunk:
                    break
                written += len(chunk)
                if written > max_bytes:
                    raise UploadTooLargeError(f"upload exceeds {max_bytes} bytes")
                f.write(chunk)
    except BaseException:
        try:
            os.remove(dest_path)
        except OSError:
            pass
        raise
    return written
