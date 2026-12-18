#!/usr/bin/env python3
"""Loa Bluetooth cho máy kiosk: tìm, ghép đôi, kết nối bằng bluetoothctl (BlueZ).

Tiếng ra loa qua cổng của BlueALSA (aplay -D bluealsa:DEV=...), không dùng dịch vụ âm thanh của phiên
đăng nhập. Mọi lệnh bluetoothctl đều có giới hạn thời gian: dịch vụ Bluetooth không chạy thì lệnh này
đứng chờ mãi.
"""
import glob
import os
import re
import shutil
import subprocess
import time

import kiosk_audio

ADAPTERS = "/sys/class/bluetooth/hci*"
MAC = r"[0-9A-F]{2}(?::[0-9A-F]{2}){5}"
MAC_RE = re.compile(rf"^{MAC}$")
DEVICE_RE = re.compile(rf"^bluealsa:DEV=({MAC}),PROFILE=a2dp$")
DEVICE_LINE = re.compile(rf"^Device ({MAC}) (.*)$")
AUDIO_SINK = "0000110b-"  # UUID "Audio Sink": loa, tai nghe
NOISE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]|[\x01\x02\r]")  # mã màu của bluetoothctl
SCAN_SEC = 12
RETRY_AFTER = 60  # loa không bắt được: chừng này giây sau mới thử lại, khỏi bắt từng thông báo phải chờ


def device_id(mac):
    """Giá trị NOTIFY_AUDIO_DEVICE của một loa Bluetooth."""
    return f"bluealsa:DEV={mac},PROFILE=a2dp"


def mac_of(device):
    """Địa chỉ loa nếu cổng phát là loa Bluetooth, không thì chuỗi rỗng."""
    m = DEVICE_RE.match(device or "")
    return m.group(1) if m else ""


def run_ctl(args, timeout=10):
    """Đầu ra của `bluetoothctl <args>`; lỗi, thiếu lệnh hay quá giờ thì chuỗi rỗng."""
    try:
        result = subprocess.run(["bluetoothctl", *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                stdin=subprocess.DEVNULL, timeout=timeout,
                                env={**os.environ, "LC_ALL": "C.UTF-8"})
    except (OSError, subprocess.SubprocessError):
        return ""
    return NOISE.sub("", result.stdout.decode(errors="replace"))


def service_running(run=subprocess.run):
    """Cả BlueZ lẫn BlueALSA đang chạy. Hỏi từng cái: is-active nhiều unit chỉ cần một cái chạy là đạt."""
    try:
        return all(run(["systemctl", "is-active", "--quiet", unit], timeout=5).returncode == 0
                   for unit in ("bluetooth.service", "bluealsa.service"))
    except (OSError, subprocess.SubprocessError):
        return False


class Bluetooth:
    def __init__(self, ctl=run_ctl, sleep=time.sleep, clock=time.monotonic, outputs=kiosk_audio.list_outputs,
                 ready=service_running):
        self.ctl, self.sleep, self.clock, self.outputs, self.ready = ctl, sleep, clock, outputs, ready
        self.failed = {}  # địa chỉ -> lúc kết nối hỏng gần nhất

    @staticmethod
    def adapter_present():
        return bool(glob.glob(ADAPTERS))

    @staticmethod
    def installed():
        return bool(shutil.which("bluetoothctl") and shutil.which("bluealsa"))

    def devices(self, which=()):
        lines = self.ctl(["devices", *which]).splitlines()
        return [m.groups() for m in (DEVICE_LINE.match(line.strip()) for line in lines) if m]

    def info(self, mac):
        text = self.ctl(["info", mac])
        fields = dict(re.findall(r"^\s*(Name|Icon|Paired|Connected): (.*?)\s*$", text, re.MULTILINE))
        return {"known": bool(re.search(r"^Device ", text, re.MULTILINE)) and "not available" not in text,
                "name": fields.get("Name", ""),
                "paired": fields.get("Paired") == "yes",
                "connected": fields.get("Connected") == "yes",
                "audio": fields.get("Icon", "").startswith("audio-") or AUDIO_SINK in text.lower()}

    def paired(self):
        """Loa đã ghép đôi với máy."""
        speakers = []
        for mac, name in self.devices(["Paired"]):
            info = self.info(mac)
            if info["audio"]:
                speakers.append({"mac": mac, "id": device_id(mac), "name": info["name"] or name,
                                 "connected": info["connected"]})
        return speakers

    def scan(self, seconds=SCAN_SEC):
        """Tìm loa đang bật chế độ ghép đôi."""
        self.ctl(["power", "on"])
        self.ctl(["--timeout", str(seconds), "scan", "on"], timeout=seconds + 10)
        found = []
        for mac, name in self.devices()[:80]:
            info = self.info(mac)
            if info["audio"] and not info["paired"]:
                found.append({"mac": mac, "name": info["name"] or name})
        return found

    def connect(self, mac):
        self.ctl(["power", "on"])
        self.ctl(["connect", mac], timeout=20)
        if self.info(mac)["connected"]:
            self.failed.pop(mac, None)
            return True
        self.failed[mac] = self.clock()
        return False

    def pair(self, mac):
        """Ghép đôi, đánh dấu tin cậy (loa tự nối lại được) rồi kết nối.

        Trả về "" nếu xong, "pair" nếu không ghép được, "connect" nếu ghép được mà chưa kết nối.
        """
        self.ctl(["power", "on"])
        if not self.info(mac)["known"]:  # BlueZ quên thiết bị chưa ghép sau 30 giây: tìm lại
            self.scan(8)
        self.ctl(["pairable", "on"])
        try:
            self.ctl(["--agent", "NoInputNoOutput", "pair", mac], timeout=40)
        finally:
            self.ctl(["pairable", "off"])  # ngoài lúc ghép thì không máy nào tự ghép vào kiosk được
        if not self.info(mac)["paired"]:
            return "pair"
        self.ctl(["trust", mac])
        return "" if self.connect(mac) else "connect"

    def forget(self, mac):
        self.ctl(["remove", mac])
        self.failed.pop(mac, None)
        return not self.info(mac)["paired"]

    def route(self, device, broken=False, retry_now=False):
        """Cổng thật sự dùng để đọc. Cổng thường thì giữ nguyên; loa Bluetooth tắt, ngoài tầm hoặc vừa
        phát hỏng (broken) thì đọc ra HDMI, để thông báo không mất."""
        mac = mac_of(device)
        if not mac:
            return device
        if not broken and self.ready():  # dịch vụ không chạy thì khỏi hỏi: bluetoothctl sẽ đứng chờ
            if self.info(mac)["connected"]:
                return device
            if retry_now or self.clock() - self.failed.get(mac, -RETRY_AFTER) >= RETRY_AFTER:
                if self.connect(mac):
                    self.sleep(2)  # BlueALSA cần chút thời gian mới mở được cổng phát
                    return device
        return kiosk_audio.fallback_device(self.outputs())


shared = Bluetooth()  # dịch vụ điều khiển dùng chung một đối tượng, để nhớ loa nào vừa không bắt được
