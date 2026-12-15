"""Which files a checkpoint's ``show_images`` may name: an absolute path to an image file there, not empty and within
Feishu's limit for an image message. The Bridge sends them as the turn runs (app/turns/turn_images.py wanted, which also
leaves out Feishu's own placeholder image) and ``covey checkpoint`` refuses the others as they are written
(core/checkpoint_write.py), so both judge a path the same way. Standard library only.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path

# What a file name must end in to go as an image (feishu/outgoing_images.py sends a reply's images by the same list).
IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff", ".tif"})
MOST = 5  # Images taken from one reading of the checkpoint.
MAX_BYTES = 10 * 1024 * 1024  # Feishu's limit for an image message.


def problem(raw) -> str:
    """Why ``raw`` (a path as the checkpoint names it) would not be sent as an image, in Chinese; '' when it would."""
    if not isinstance(raw, str) or not raw.strip():
        return "要写图片文件的路径"
    path = Path(raw)
    if not path.is_absolute():
        return "要是绝对路径"
    if path.suffix.lower() not in IMAGE_SUFFIXES:
        return "不是图片文件（" + "、".join(sorted(IMAGE_SUFFIXES)) + "）"
    try:
        info = os.stat(path)
    except (OSError, ValueError):
        return "文件不存在"
    if not stat.S_ISREG(info.st_mode):
        return "不是普通文件"
    if info.st_size == 0:
        return "是空文件"
    if info.st_size > MAX_BYTES:
        return f"超过 {MAX_BYTES // (1024 * 1024)} MB"
    return ""
