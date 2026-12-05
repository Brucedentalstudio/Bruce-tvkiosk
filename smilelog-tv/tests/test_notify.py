"""Kiểm tra đọc thông báo Smilelog: localize tiếng Việt, mẫu câu theo mức độ,
endpoint /notify và /pendingNotifs của smilelog-tv-control.

Chạy: python3 -m unittest discover -s smilelog-tv/tests
"""
import importlib.machinery
import importlib.util
import json
import os
import socketserver
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.modules.setdefault("grp", types.ModuleType("grp"))
if not hasattr(socketserver, "UnixStreamServer"):
    socketserver.UnixStreamServer = socketserver.TCPServer

# notify_tts.py nằm cạnh smilelog-tv-control trong thư mục cha của tests/
sys.path.insert(0, os.path.abspath(os.path.join(HERE, "..")))
import notify_tts  # noqa: E402

_loader = importlib.machinery.SourceFileLoader("smilelog_tv_control", os.path.join(HERE, "..", "smilelog-tv-control"))
_spec = importlib.util.spec_from_loader(_loader.name, _loader)
ctl = importlib.util.module_from_spec(_spec)
_loader.exec_module(ctl)


def write_conf(text):
    f = tempfile.NamedTemporaryFile("w", suffix=".conf", delete=False, encoding="utf-8")
    f.write(text)
    f.close()
    return f.name


class FakeActions:
    def __init__(self, mode="full"):
        self._mode = mode

    def mode(self):
        return self._mode

    def modes(self):
        return ["tv", "full"]


class Localize(unittest.TestCase):
    def test_job_ready_with_params(self):
        item = {
            "titleKey": "notifications.messages.jobReady.title",
            "messageKey": "notifications.messages.jobReady.message",
            "params": {"jobType": "Mill", "material": "Zirconia", "patientName": "Nguyễn Văn A"},
        }
        text = notify_tts.speech_text(item)
        self.assertEqual(text, "Thông báo: Công việc sản xuất đã sẵn sàng để nhận. "
                              "CNC 5 trục - ,Gi,cô,ni,a, (Nguyễn Văn A) đã sẵn sàng và đang chờ được nhận.")

    def test_missing_param_falls_back_to_raw(self):
        item = {
            "titleKey": "notifications.messages.jobReady.title",
            "messageKey": "notifications.messages.jobReady.message",
            "params": {"jobType": "Mill"},
            "title": "Job ready", "message": "raw message",
        }
        # message còn {material}/{patientName}: bỏ bản localize, đọc Title/Message gốc
        self.assertEqual(notify_tts.speech_text(item), "Thông báo: Công việc sản xuất đã sẵn sàng để nhận. raw message")

    def test_unknown_key_uses_raw(self):
        item = {"titleKey": "khong.co", "messageKey": None, "title": "T", "message": "M", "severity": 1}
        self.assertEqual(notify_tts.speech_text(item), "Thông báo: T. M")

    def test_severity_templates(self):
        base = {"title": "T", "message": "M"}
        self.assertEqual(notify_tts.speech_text({**base, "severity": 1}), "Thông báo: T. M")
        self.assertEqual(notify_tts.speech_text({**base, "severity": 2}), "Cảnh báo: T. M. Vui lòng kiểm tra.")
        self.assertEqual(notify_tts.speech_text({**base, "severity": 3}), "Báo động khẩn cấp: T. M. Yêu cầu xử lý ngay.")
        self.assertEqual(notify_tts.speech_text(base), "Thông báo: T. M")  # thiếu severity = Info

    def test_spoken_date(self):
        self.assertEqual(notify_tts._spoken_date("7/1/2026 8:12 AM"), "ngày 1 tháng 7 năm 2026, lúc 8 giờ 12 phút sáng")
        self.assertEqual(notify_tts._spoken_date("12/25/2026 3:00 PM"), "ngày 25 tháng 12 năm 2026, lúc 3 giờ chiều")
        self.assertEqual(notify_tts._spoken_date("7/1/2026"), "ngày 1 tháng 7 năm 2026")
        self.assertEqual(notify_tts._spoken_date("khong doc duoc"), "khong doc duoc")


class NotifySettings(unittest.TestCase):
    def test_defaults(self):
        s = ctl.settings({}, "full")
        self.assertFalse(s["notify_enabled"])
        self.assertEqual((s["notify_poll_sec"], s["notify_show_sec"]), (30, 15))
        self.assertEqual((s["notify_quiet_start"], s["notify_quiet_end"]), ("", ""))
        self.assertEqual(s["notify_voice"], notify_tts.DEFAULT_VOICE)
        self.assertEqual(s["notify_audio_device"], "")

    def test_values_and_validation(self):
        s = ctl.settings({"NOTIFY_ENABLED": "yes", "NOTIFY_POLL_SEC": "45", "NOTIFY_SHOW_SEC": "20",
                          "NOTIFY_QUIET_START": "22:00", "NOTIFY_QUIET_END": "06:30"}, "full")
        self.assertTrue(s["notify_enabled"])
        self.assertEqual((s["notify_poll_sec"], s["notify_show_sec"]), (45, 20))
        self.assertEqual((s["notify_quiet_start"], s["notify_quiet_end"]), ("22:00", "06:30"))
        bad = ctl.settings({"NOTIFY_POLL_SEC": "5", "NOTIFY_SHOW_SEC": "999", "NOTIFY_QUIET_START": "25:00",
                            "NOTIFY_VOICE": "../../etc/passwd"}, "full")
        self.assertEqual((bad["notify_poll_sec"], bad["notify_show_sec"]), (0, 0))
        self.assertEqual((bad["notify_quiet_start"], bad["notify_quiet_end"]), ("", ""))
        self.assertEqual(bad["notify_voice"], notify_tts.DEFAULT_VOICE)
        hdmi = ctl.settings({"NOTIFY_AUDIO_DEVICE": "plughw:CARD=PCH,DEV=3"}, "full")
        self.assertEqual(hdmi["notify_audio_device"], "plughw:CARD=PCH,DEV=3")
        self.assertEqual(ctl.settings({"NOTIFY_AUDIO_DEVICE": "x; reboot"}, "full")["notify_audio_device"], "")


class NotifierTest(unittest.TestCase):
    def setUp(self):
        self.spoken = []
        self.notifier = ctl.Notifier(speak=lambda text, *_: self.spoken.append(text) or True)
        self.conf_on = write_conf('NOTIFY_ENABLED="yes"\n')
        self.conf_off = write_conf('NOTIFY_ENABLED="no"\n')
        self.conf_quiet = write_conf('NOTIFY_ENABLED="yes"\nNOTIFY_QUIET_START="00:00"\nNOTIFY_QUIET_END="23:59"\n')

    def tearDown(self):
        for p in (self.conf_on, self.conf_off, self.conf_quiet):
            os.unlink(p)

    def test_accepts_and_dedups(self):
        items = [{"id": 1}, {"id": 2}]
        self.assertEqual(self.notifier.submit(items, ctl.read_conf(self.conf_on), "full"), 2)
        # tab khác gửi lại cùng id: trùng, không nhận
        self.assertEqual(self.notifier.submit([{"id": 1}], ctl.read_conf(self.conf_on), "full"), 0)
        self.assertEqual(len(self.spoken), 2)
        self.assertEqual(self.notifier.take_pending(), items)
        self.assertEqual(self.notifier.take_pending(), [])  # lấy rồi thì hết

    def test_disabled_quiet_and_training(self):
        conf = ctl.read_conf(self.conf_on)
        self.assertEqual(self.notifier.submit([{"id": 1}], ctl.read_conf(self.conf_off), "full"), 0)
        self.assertEqual(self.notifier.submit([{"id": 1}], self.conf_quiet and ctl.read_conf(self.conf_quiet), "full"), 0)
        self.assertEqual(self.notifier.submit([{"id": 1}], conf, "training"), 0)
        self.assertEqual(self.spoken, [])

    def test_batches_do_not_overlap(self):
        guard = threading.Lock()
        running, peak, done = [0], [0], []

        def slow_speak(text, *_):
            with guard:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
            time.sleep(0.1)
            with guard:
                running[0] -= 1
                done.append(text)
            return True

        notifier = ctl.Notifier(speak=slow_speak)
        conf = ctl.read_conf(self.conf_on)
        notifier.submit([{"id": 1}], conf, "full")
        notifier.submit([{"id": 2}], conf, "full")
        deadline = time.time() + 3
        while len(done) < 2 and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual((len(done), peak[0]), (2, 1))

    def test_speak_reports_failure(self):
        ok = types.SimpleNamespace(returncode=0, stdout=b"\x00\x00")
        bad = types.SimpleNamespace(returncode=1, stdout=b"", stderr=b"aplay: loi thu")
        with mock.patch.object(notify_tts.shutil, "which", return_value="piper"):
            with mock.patch.object(notify_tts.subprocess, "run", side_effect=[ok, ok]) as run:
                self.assertTrue(notify_tts.speak("xin chào"))
                self.assertNotIn("-D", run.call_args.args[0])  # trống = cổng mặc định
            with mock.patch.object(notify_tts.subprocess, "run", side_effect=[ok, ok]) as run:
                self.assertTrue(notify_tts.speak("xin chào", device="plughw:0,3"))
                self.assertEqual(run.call_args.args[0][2:4], ["-D", "plughw:0,3"])
            with mock.patch.object(notify_tts.subprocess, "run", side_effect=[ok, bad]):
                self.assertFalse(notify_tts.speak("xin chào"))  # aplay lỗi (không có loa)
            with mock.patch.object(notify_tts.subprocess, "run",
                                   side_effect=notify_tts.subprocess.TimeoutExpired("piper", 1)):
                self.assertFalse(notify_tts.speak("xin chào"))
        with mock.patch.object(notify_tts.shutil, "which", return_value=None):
            self.assertFalse(notify_tts.speak("xin chào"))  # chưa cài Piper

    def test_bad_payload(self):
        conf = ctl.read_conf(self.conf_on)
        self.assertEqual(self.notifier.submit(None, conf, "full"), 0)
        self.assertEqual(self.notifier.submit("x", conf, "full"), 0)
        self.assertEqual(self.notifier.submit([{}, {"id": None}, {"id": 5}], conf, "full"), 1)


class NotifyEndpoint(unittest.TestCase):
    def setUp(self):
        self.conf = write_conf('NOTIFY_ENABLED="yes"\n')
        self.old_conf, ctl.CONF = ctl.CONF, self.conf
        self.spoken = []
        notifier = ctl.Notifier(speak=lambda text, *_: self.spoken.append(text) or True)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0),
                                          ctl.make_handler(FakeActions(), "bi-mat", notifier=notifier))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        ctl.CONF = self.old_conf
        os.unlink(self.conf)

    def post(self, path, body, token="bi-mat"):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(),
                                     headers={"X-Smilelog-Token": token, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.load(r)

    def get(self, path, token="bi-mat"):
        req = urllib.request.Request(self.base + path, headers={"X-Smilelog-Token": token})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.load(r)

    def test_notify_needs_token(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.post("/notify", {"items": [{"id": 1}]}, token="sai")
        self.assertEqual(e.exception.code, 403)
        e.exception.close()

    def test_notify_then_pending(self):
        items = [{"id": 7, "title": "Ca mới", "message": "m", "severity": 2}]
        self.assertEqual(self.post("/notify", {"items": items})["accepted"], 1)
        deadline = time.time() + 2
        while not self.spoken and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.spoken, ["Cảnh báo: Ca mới. m. Vui lòng kiểm tra."])
        self.assertEqual(self.get("/pendingNotifs")["items"], items)
        self.assertEqual(self.get("/pendingNotifs")["items"], [])

    def test_notify_bad_json(self):
        req = urllib.request.Request(self.base + "/notify", data=b"khong-phai-json",
                                     headers={"X-Smilelog-Token": "bi-mat"})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(e.exception.code, 400)
        e.exception.close()


if __name__ == "__main__":
    unittest.main()