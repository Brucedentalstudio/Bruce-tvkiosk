#!/usr/bin/env python3
"""Phần sau của trang Cài đặt trên TV: đọc và lưu cấu hình, thử tiếng, cập nhật, khởi động lại.

smilelog-tv-control (quyền root) gọi; mọi giá trị từ trang được kiểm bằng kiosk_settings.
"""
import os
import shutil
import socket
import subprocess
import sys
import threading

import kiosk_audio
import kiosk_bt
import kiosk_settings
import notify_tts

VOICES_CMD = os.environ.get("SMILELOG_TV_VOICES", "/usr/local/bin/smilelog-tv-voices")
VOICES_UNIT = "smilelog-tv-voices"
UPDATE_UNIT = "smilelog-tv-update-now"
VIENEU_PYTHON = os.environ.get("SMILELOG_TV_VIENEU_PYTHON", "/opt/smilelog-tv-tts/venv/bin/python")
INSTALLED_FROM = os.environ.get("SMILELOG_TV_INSTALLED_FROM", "/usr/local/share/smilelog-tv/installed-from")
TEST_SENTENCE = "Đây là câu thử âm thanh của máy kiosk Smilelog."
# Đổi một trong các khoá này thì chạy smilelog-tv-voices: cài thêm giọng hoặc Bluetooth, đổi model, tắt bớt.
VOICE_KEYS = ("NOTIFY_ENABLED", "NOTIFY_ENGINE", "NOTIFY_VIENEU_MODEL", "NOTIFY_BLUETOOTH")
SOUND_KEYS = ("NOTIFY_AUDIO_DEVICE", "NOTIFY_HDMI_SOUND")


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def _output(args, timeout=10):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def start_unit(unit, command):
    """Chạy lệnh trong một unit riêng: dịch vụ này khởi động lại (khi cập nhật) cũng không giết lệnh."""
    try:
        return subprocess.run(["systemd-run", "--collect", "--quiet", f"--unit={unit}", *command],
                              capture_output=True, timeout=15).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def unit_running(unit):
    return _output(["systemctl", "is-active", f"{unit}.service"]) in ("active", "activating")


class Admin:
    def __init__(self, actions, notifier, read_conf, conf_path, defaults, pin,
                 audio=kiosk_audio, start=start_unit, running=unit_running, bt=kiosk_bt.shared):
        self.actions, self.notifier = actions, notifier
        self.read_conf, self.conf_path, self.defaults = read_conf, conf_path, defaults
        self.pin = pin
        self.audio, self.start, self.running = audio, start, running
        self.bt, self.bt_lock = bt, threading.Lock()  # một lúc một lệnh Bluetooth

    def _bluetooth_state(self):
        state = {"adapter": self.bt.adapter_present(), "installed": self.bt.installed(),
                 "installing": self.running(VOICES_UNIT), "running": False, "devices": []}
        if state["installed"] and self.bt.ready():
            state.update(running=True, devices=self.bt.paired())
        return state

    def bluetooth(self, action, body):
        """Lệnh loa Bluetooth từ trang Cài đặt: scan, pair, connect, forget."""
        mac = str(body.get("mac", "")).upper() if isinstance(body, dict) else ""
        if action != "scan" and not kiosk_bt.MAC_RE.match(mac):
            return 400, {"error": "invalid", "fields": ["mac"]}
        if not (self.bt.installed() and self.bt.ready()):
            return 200, {"ok": False, "error": "off"}
        if not self.bt_lock.acquire(blocking=False):
            return 200, {"ok": False, "error": "busy"}
        try:
            if action == "scan":
                return 200, {"ok": True, "found": self.bt.scan()}
            if action == "pair":
                error = self.bt.pair(mac)
                log(f"Ghép đôi loa Bluetooth: {error and 'lỗi ' + error or 'xong'}")
                return 200, {"ok": not error, "error": error, "id": kiosk_bt.device_id(mac)}
            if action == "connect":
                return 200, {"ok": self.bt.connect(mac)}
            ok = self.bt.forget(mac)
            device = self._values()["NOTIFY_AUDIO_DEVICE"]
            if ok and device == kiosk_bt.device_id(mac):  # quên đúng loa đang dùng: trả cổng phát về HDMI
                device = kiosk_audio.fallback_device(self.audio.list_outputs())
                kiosk_settings.write_conf(self.conf_path, {"NOTIFY_AUDIO_DEVICE": device})
            return 200, {"ok": ok, "device": device}
        finally:
            self.bt_lock.release()

    def _values(self):
        conf = self.read_conf()
        return {k: conf.get(k, self.defaults.get(k, "")) for k in kiosk_settings.VALIDATORS}

    def _outputs(self):
        outputs = self.audio.list_outputs()
        for o in outputs:
            o["sound_on"] = self.audio.hdmi_switch(o["id"], outputs) if o["hdmi"] else None
        return outputs

    def _version(self):
        try:
            with open(INSTALLED_FROM, encoding="utf-8") as f:
                source = f.read().strip()
        except OSError:
            source = ""
        return source if source.startswith("Cài tay") else self.actions._cli("version")

    def config(self):
        conf = self.read_conf()
        vieneu = notify_tts.vieneu_status()
        vieneu["installed"] = os.path.exists(VIENEU_PYTHON)
        vieneu["installing"] = self.running(VOICES_UNIT)
        return {
            "host": socket.gethostname(),
            "values": self._values(),
            "outputs": self._outputs(),
            "bluetooth": self._bluetooth_state(),
            "vieneu": vieneu,
            "piper_installed": bool(shutil.which("piper")),
            "mode": self.actions.mode(),
            "modes": self.actions.modes(),
            "version": self._version(),
            "update_branch": conf.get("UPDATE_BRANCH") or "main",
            "update_check_min": conf.get("AUTO_UPDATE_CHECK_MIN", "10"),
            "updating": self.running(UPDATE_UNIT),
            "pin_set": self.pin.is_set(),
        }

    def save(self, body):
        """{"values": {KEY: "..."}, "mode": "...", "pin": "1234" | ""} -> (mã HTTP, trả lời)."""
        if not isinstance(body, dict):
            return 400, {"error": "bad json"}
        clean, bad = kiosk_settings.validate(body.get("values") or {})
        mode = body.get("mode")
        if mode is not None and mode not in self.actions.modes():
            bad.append("mode")
        new_pin = body.get("pin")
        if new_pin is not None and not (isinstance(new_pin, str) and
                                        (new_pin == "" or kiosk_settings.PIN_RE.match(new_pin))):
            bad.append("pin")
        if bad:  # sai một giá trị thì không lưu gì: trang và máy không lệch nhau
            return 400, {"error": "invalid", "fields": bad}
        before = self._values()
        changed = {k: v for k, v in clean.items() if before.get(k) != v}
        try:
            if changed:
                kiosk_settings.write_conf(self.conf_path, changed)
                log(f"Đã lưu cấu hình: {', '.join(sorted(changed))}")
            if new_pin is not None:
                self.pin.set(new_pin)
                log("Đã đổi mã PIN trang Cài đặt")
        except OSError as e:
            log(f"Không ghi được cấu hình: {e}")
            return 500, {"error": "write failed"}
        warnings = []
        # Lần lưu nào cũng đặt lại công tắc (lệnh lặp lại được); chỉ cảnh báo khi vừa đổi phần âm thanh.
        if not self.apply_sound() and any(k in changed for k in SOUND_KEYS):
            warnings.append("hdmi")
        if any(k in changed for k in VOICE_KEYS):
            # Lượt đang chạy không mở thêm được, nhưng nó tự đọc lại cấu hình trước khi thoát.
            if not self.start(VOICES_UNIT, [VOICES_CMD]) and not self.running(VOICES_UNIT):
                warnings.append("voices")
        switched = False
        if mode is not None and mode != self.actions.mode():
            switched = self.actions.run("set", mode)  # sau cùng: đổi chế độ là mở lại trình duyệt
        return 200, {"ok": True, "changed": sorted(changed), "mode_switching": switched, "warnings": warnings}

    def apply_sound(self):
        """Đặt công tắc tiếng của cổng HDMI đang dùng theo NOTIFY_HDMI_SOUND. False: cần mà không được."""
        values = self._values()
        outputs = self.audio.list_outputs()
        device = values["NOTIFY_AUDIO_DEVICE"]
        if kiosk_bt.mac_of(device):  # loa Bluetooth không có công tắc; cổng dự phòng được kiểm trước khi đọc
            return True
        want = values["NOTIFY_HDMI_SOUND"] != "no"
        current = self.audio.hdmi_switch(device, outputs)
        if current is None:
            # Cổng mặc định, cổng không có công tắc: không cần làm gì. Không thấy cổng đã chọn (card âm
            # thanh chưa lên) thì coi là chưa đặt được.
            return not device or self.audio.find_output(device, outputs) is not None
        return self.audio.set_hdmi_switch(device, want, outputs)

    def restore_sound(self, tries=10, wait=lambda: None):
        """Lúc dịch vụ khởi động: bật lại công tắc nếu cấu hình muốn có tiếng, hoặc nối sẵn loa Bluetooth.
        Card âm thanh và Bluetooth đều có thể lên muộn."""
        for _ in range(tries):
            values = self._values()
            device = values["NOTIFY_AUDIO_DEVICE"]
            if kiosk_bt.mac_of(device):
                if self.bt.route(device, retry_now=True) == device:
                    return
                wait()
                continue
            if values["NOTIFY_HDMI_SOUND"] == "no" or not values["NOTIFY_AUDIO_DEVICE"]:
                return
            if self.apply_sound():
                return
            wait()
        log("Chưa chuẩn bị được cổng phát tiếng đã chọn")

    def test(self, body, voice_test):
        """Đọc câu thử với các giá trị đang chọn trên trang (chưa cần lưu)."""
        if not isinstance(body, dict):
            return 400, {"error": "bad json"}
        values = self._values()
        chosen = body.get("values") if isinstance(body.get("values"), dict) else {}
        wanted = {k: v for k, v in chosen.items()
                  if k in ("NOTIFY_AUDIO_DEVICE", "NOTIFY_VOLUME", "NOTIFY_HDMI_SOUND",
                           "NOTIFY_ENGINE", "NOTIFY_VIENEU_VOICE")}
        clean, bad = kiosk_settings.validate(wanted)
        if bad:
            return 400, {"error": "invalid", "fields": bad}
        saved_on = values["NOTIFY_HDMI_SOUND"] != "no"
        values.update(clean)
        text = str(body.get("text") or "").strip()[:200] if voice_test else ""
        opts = {
            "engine": values["NOTIFY_ENGINE"] if voice_test else "piper",
            "piper_voice": self.read_conf().get("NOTIFY_VOICE") or self.defaults.get("NOTIFY_VOICE"),
            "vieneu_voice": values["NOTIFY_VIENEU_VOICE"],
            "device": values["NOTIFY_AUDIO_DEVICE"],
            "volume": int(values["NOTIFY_VOLUME"] or 100),
            "wait": 0,  # người đang đứng chờ: model chưa sẵn sàng thì báo ngay
        }
        if not self.notifier.speak_lock.acquire(timeout=20):
            return 200, {"ok": False, "error": "busy"}
        try:
            # Nghe thử thì không đọc thay ra HDMI: người đứng chờ cần biết loa đã chọn có phát được không.
            device = opts["device"]
            if kiosk_bt.mac_of(device) and self.bt.route(device, retry_now=True) != device:
                return 200, {"ok": False, "error": "bt-offline"}
            outputs = self.audio.list_outputs()
            was = self.audio.hdmi_switch(opts["device"], outputs)
            unmuted = was is False and values["NOTIFY_HDMI_SOUND"] == "yes"
            if unmuted:  # công tắc đang tắt mà người nghe thử muốn có tiếng
                self.audio.set_hdmi_switch(opts["device"], True, outputs, store=False)
            try:
                engine = self.notifier.speak(text or TEST_SENTENCE, opts)
                if not engine and not voice_test and not shutil.which("piper"):
                    chime = [self.audio.apply_volume(self.audio.chime(), opts["volume"])]
                    engine = "chime" if self.audio.play(chime, 22050, opts["device"]) else ""
            finally:
                # Cấu hình đã lưu muốn có tiếng thì để bật; chỉ trả lại khi người dùng mới gạt thử, chưa lưu.
                if unmuted and not saved_on:
                    self.audio.set_hdmi_switch(opts["device"], False, outputs, store=False)
        finally:
            self.notifier.speak_lock.release()
        return 200, {"ok": bool(engine), "engine": engine or "",
                     "muted": was is False and values["NOTIFY_HDMI_SOUND"] == "no"}

    def update(self):
        ok = self.start(UPDATE_UNIT, [self.actions.cli, "update"])
        return 200, {"ok": ok}

    def reboot(self):
        log("Khởi động lại máy theo lệnh từ trang Cài đặt")
        # Trì hoãn một chút để câu trả lời kịp về tới trang.
        ok = self.start("smilelog-tv-reboot-now", ["/bin/sh", "-c", "sleep 2; systemctl reboot"])
        return 200, {"ok": ok}

    def install_voices(self):
        return 200, {"ok": self.start(VOICES_UNIT, [VOICES_CMD])}
