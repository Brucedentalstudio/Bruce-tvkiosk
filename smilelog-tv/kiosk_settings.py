#!/usr/bin/env python3
"""Lưu cấu hình từ trang Cài đặt trên TV vào /etc/smilelog-tv.conf, và mã PIN của trang đó.

File cấu hình được bash đọc bằng quyền root (`. /etc/smilelog-tv.conf`), nên mọi giá trị ghi vào phải
qua bộ kiểm riêng của khoá đó: chỉ khoá có trong VALIDATORS mới ghi được, không giá trị nào chứa
được dấu nháy, $, ` hay \\.
"""
import hashlib
import hmac
import os
import re
import secrets
import tempfile
import threading
import time
import unicodedata

from kiosk_audio import DEVICE_RE

HHMM = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
VOICE_RE = re.compile(r"^[\w .-]{1,40}$")
PIN_RE = re.compile(r"^[0-9]{4,8}$")


def _choice(*allowed):
    return lambda v: v if v in allowed else None


def _int(lo, hi, off=False):
    """Số nguyên trong [lo, hi]; off=True thì nhận thêm 0 (tắt)."""
    def check(v):
        if not re.fullmatch(r"[0-9]{1,5}", v):
            return None
        n = int(v)
        return str(n) if lo <= n <= hi or (off and n == 0) else None
    return check


def _time(v):
    return v if v == "" or HHMM.match(v) else None


def _voice(v):
    v = unicodedata.normalize("NFC", v)
    return v if v == "" or VOICE_RE.match(v) else None


def _device(v):
    return v if v == "" or DEVICE_RE.match(v) else None


VALIDATORS = {
    "NOTIFY_ENABLED": _choice("yes", "no"),
    "NOTIFY_POLL_SEC": _int(10, 300),
    "NOTIFY_SHOW_SEC": _int(3, 120),
    "NOTIFY_QUIET_START": _time,
    "NOTIFY_QUIET_END": _time,
    "NOTIFY_LEVEL": _choice("all", "warn", "alarm"),
    "NOTIFY_VOLUME": _int(20, 100),
    "NOTIFY_ENGINE": _choice("auto", "vieneu", "piper"),
    "NOTIFY_VIENEU_MODEL": _choice("turbo", "nano"),
    "NOTIFY_VIENEU_VOICE": _voice,
    "NOTIFY_AUDIO_DEVICE": _device,
    "NOTIFY_HDMI_SOUND": _choice("yes", "no"),
    "NOTIFY_BLUETOOTH": _choice("yes", "no"),
    "BURNIN_SAVER_EVERY_MIN": _int(5, 1440, off=True),
    "BURNIN_SAVER_SEC": _int(5, 600, off=True),
    "DIM_START": _time,
    "DIM_END": _time,
    "KHO_ROTATE_SEC": _int(5, 3600, off=True),
}


def validate(changes):
    """{khoá: giá trị} từ giao diện -> (giá trị sạch, danh sách khoá bị từ chối)."""
    clean, bad = {}, []
    if not isinstance(changes, dict):
        return clean, ["*"]
    for key, value in changes.items():
        check = VALIDATORS.get(key)
        result = check(value) if check and isinstance(value, str) else None
        if result is None:
            bad.append(str(key)[:40])
        else:
            clean[key] = result
    return clean, bad


_write_lock = threading.Lock()


def write_conf(path, clean):
    """Thay dòng KEY=... đang có (mọi dòng trùng khoá), thiếu thì thêm cuối file. Ghi nguyên tử."""
    with _write_lock:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
        missing = dict(clean)
        for i, line in enumerate(lines):
            m = re.match(r"^\s*([A-Z_][A-Z0-9_]*)=", line)
            if m and m.group(1) in clean:
                lines[i] = f'{m.group(1)}="{clean[m.group(1)]}"'
                missing.pop(m.group(1), None)
        if missing:
            lines.append("")
            lines.append("# Đặt từ trang Cài đặt trên TV")
            lines += [f'{k}="{v}"' for k, v in missing.items()]
        stat = os.stat(path)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".smilelog-tv.conf.")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write("\n".join(lines) + "\n")
            os.chmod(tmp, stat.st_mode & 0o777)
            if hasattr(os, "chown"):
                try:
                    os.chown(tmp, stat.st_uid, stat.st_gid)
                except PermissionError:
                    pass
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)


class Pin:
    """Mã PIN của trang Cài đặt, lưu dạng băm trong file chỉ root đọc. Sai nhiều lần thì khoá tạm."""

    TRIES, LOCK_SEC, ITERATIONS = 5, 60, 100_000

    def __init__(self, path, clock=time.monotonic):
        self.path, self.clock = path, clock
        self.lock = threading.Lock()
        self.failed, self.locked_until = 0, 0.0

    def _read(self):
        try:
            with open(self.path, encoding="ascii") as f:
                salt, digest = f.read().strip().split(":")
            return bytes.fromhex(salt), bytes.fromhex(digest)
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            return b"", b""  # file hỏng hoặc không đọc được: coi là có PIN, không mã nào đúng

    def is_set(self):
        return self._read() is not None

    def _hash(self, pin, salt):
        return hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, self.ITERATIONS)

    def check(self, pin):
        """"ok" | "wrong" | "locked". Chưa đặt PIN thì luôn "ok"."""
        with self.lock:
            stored = self._read()
            if stored is None:
                return "ok"
            if self.clock() < self.locked_until:
                return "locked"
            if not pin:
                return "wrong"  # trang chưa gửi mã: không tính là một lần đoán sai
            salt, digest = stored
            if PIN_RE.match(pin) and salt and hmac.compare_digest(self._hash(pin, salt), digest):
                self.failed = 0
                return "ok"
            self.failed += 1
            if self.failed >= self.TRIES:
                self.failed, self.locked_until = 0, self.clock() + self.LOCK_SEC
                return "locked"
            return "wrong"

    def set(self, pin):
        """Đặt PIN mới (4 đến 8 chữ số); chuỗi trống thì bỏ PIN. Trả False nếu mã không hợp lệ."""
        if pin == "":
            try:
                os.unlink(self.path)
            except FileNotFoundError:
                pass
            return True
        if not PIN_RE.match(pin):
            return False
        salt = secrets.token_bytes(16)
        fd = os.open(self.path + ".moi", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(f"{salt.hex()}:{self._hash(pin, salt).hex()}\n")
        os.replace(self.path + ".moi", self.path)
        return True
