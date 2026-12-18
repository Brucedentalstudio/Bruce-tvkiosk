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
        self.assertEqual(self.notifier.submit(items, ctl.read_conf(self.conf_on), "full"), [1, 2])
        # tab khác gửi lại cùng id: trùng, không nhận
        self.assertEqual(self.notifier.submit([{"id": 1}], ctl.read_conf(self.conf_on), "full"), [])
        self.assertEqual(len(self.spoken), 2)
        self.assertEqual(self.notifier.take_pending(), items)
        self.assertEqual(self.notifier.take_pending(), [])  # lấy rồi thì hết

    def test_disabled_quiet_and_training(self):
        conf = ctl.read_conf(self.conf_on)
        self.assertEqual(self.notifier.submit([{"id": 1}], ctl.read_conf(self.conf_off), "full"), [])
        self.assertEqual(self.notifier.submit([{"id": 1}], ctl.read_conf(self.conf_quiet), "full"), [])
        self.assertEqual(self.notifier.submit([{"id": 1}], conf, "training"), [])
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

    def test_speaking_while_batches_wait_or_play(self):
        release = threading.Event()
        notifier = ctl.Notifier(speak=lambda *_: release.wait(2) or True)
        self.assertFalse(notifier.speaking)
        notifier.submit([{"id": 1}], ctl.read_conf(self.conf_on), "full")
        self.assertTrue(notifier.speaking)  # ngay khi nhận: tiện ích tắt tiếng tab nhạc trước khi máy cất tiếng
        release.set()
        deadline = time.time() + 3
        while notifier.speaking and time.time() < deadline:
            time.sleep(0.02)
        self.assertFalse(notifier.speaking)

    def test_level_filter_leaves_lower_ones_unaccepted(self):
        items = [{"id": 1, "severity": 1}, {"id": 2, "severity": 2}, {"id": 3, "severity": 3}, {"id": 4}]
        for level, ids in (("all", [1, 2, 3, 4]), ("warn", [2, 3]), ("alarm", [3])):
            notifier = ctl.Notifier(speak=lambda *_: True)
            self.assertEqual(notifier.submit(items, {"NOTIFY_ENABLED": "yes", "NOTIFY_LEVEL": level}, "full"), ids)
            self.assertEqual([i["id"] for i in notifier.take_pending()], ids)

    def test_speak_gets_item_and_options(self):
        seen = []
        notifier = ctl.Notifier(speak=lambda what, opts: seen.append((what, opts)) or "piper",
                                keep_sound_on=lambda device: False)
        notifier.submit([{"id": 9}], {"NOTIFY_ENABLED": "yes", "NOTIFY_VOLUME": "60", "NOTIFY_ENGINE": "vieneu",
                                      "NOTIFY_VIENEU_VOICE": "Trúc Ly", "NOTIFY_AUDIO_DEVICE": "plughw:0,3"}, "full")
        deadline = time.time() + 2
        while not seen and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(seen[0], ({"id": 9}, {"engine": "vieneu", "piper_voice": notify_tts.DEFAULT_VOICE,
                                                "vieneu_voice": "Trúc Ly", "device": "plughw:0,3", "volume": 60}))

    def test_hdmi_switch_is_checked_before_each_reading(self):
        for wanted, expected in (("yes", ["bật plughw:0,3", 1, "bật plughw:0,3", 2]), ("no", [1, 2])):
            done = []
            notifier = ctl.Notifier(speak=lambda what, opts: done.append(what["id"]) or "piper",
                                    keep_sound_on=lambda device: done.append(f"bật {device}"))
            notifier.submit([{"id": 1}, {"id": 2}], {"NOTIFY_ENABLED": "yes", "NOTIFY_HDMI_SOUND": wanted,
                                                     "NOTIFY_AUDIO_DEVICE": "plughw:0,3"}, "full")
            deadline = time.time() + 2
            while len(done) < len(expected) and time.time() < deadline:
                time.sleep(0.02)
            self.assertEqual(done, expected, wanted)

    def test_bad_payload(self):
        conf = ctl.read_conf(self.conf_on)
        self.assertEqual(self.notifier.submit(None, conf, "full"), [])
        self.assertEqual(self.notifier.submit("x", conf, "full"), [])
        self.assertEqual(self.notifier.submit([{}, {"id": None}, {"id": 5}], conf, "full"), [5])


class Speech(unittest.TestCase):
    def test_vieneu_gets_real_words_and_title_case_names(self):
        item = {"titleKey": "notifications.messages.jobReady.title",
                "messageKey": "notifications.messages.jobReady.message",
                "params": {"jobType": "Mill", "material": "PMMA", "patientName": "NGUYỄN VĂN AN"}}
        self.assertIn("CNC 5 trục - P M M A (Nguyễn Văn An) đã sẵn sàng", notify_tts.speech_text(item, "vieneu"))
        self.assertEqual(notify_tts.normalize("Phôi ZR-98 của PHẠM B đã QC, mã AB12"),
                         "Phôi ZR-98 của Phạm B đã QC, mã AB12")

    def test_case_codes_are_not_read(self):
        for raw, spoken in (
            ("An đã bình luận trên đơn KH999.26001.A: xem lại", "An đã bình luận trên đơn: xem lại"),
            ("đơn KH999.26001.A1, Nguyễn Văn A.", "đơn, Nguyễn Văn A."),
            ("Việc mới: Thiết kế · KH999.26001.1 · Nguyễn Văn A.", "Việc mới: Thiết kế · Nguyễn Văn A."),
            ("Thông báo: Sắp tới hạn. KH999.26001 · Thiết kế còn 2 giờ.", "Thông báo: Sắp tới hạn. Thiết kế còn 2 giờ."),
            ("Thông báo: Chưa xong: BS999.26001.A. Mời xem.", "Thông báo: Chưa xong. Mời xem."),
            ("Đổi vật liệu. Lý do: hỏng. Ca KH 999.26001.A", "Đổi vật liệu. Lý do: hỏng."),
            ("Ca KH999.26001.A (Nguyễn Văn A) đã giao.", "Ca (Nguyễn Văn A) đã giao."),
            ("Làm lại theo ca (KH999.26001) hôm trước", "Làm lại theo ca hôm trước"),
        ):
            self.assertEqual(notify_tts.strip_case_codes(raw), spoken, raw)

    def test_other_codes_and_numbers_are_kept(self):
        text = "Phôi ZR-98 (A2) còn 3.5, hạn 5/12/2026 08:30. Phòng khám KH999, ticket 10233, giá 1.500000."
        self.assertEqual(notify_tts.strip_case_codes(text, {"orderNumber": None}), text)
        self.assertEqual(notify_tts.strip_case_codes("còn 12 ca, đơn 12", {"orderNumber": "12"}), "còn 12 ca, đơn 12")

    def test_order_number_from_params_is_dropped_in_any_format(self):
        item = {"severity": 1, "titleKey": "notifications.messages.orderEditRequested.title",
                "messageKey": "notifications.messages.orderEditRequested.message",
                "params": {"userName": "An", "orderNumber": "X-2026/7", "preview": "đổi màu KH999.26002.B"}}
        for engine in ("piper", "vieneu"):
            self.assertEqual(notify_tts.speech_text(item, engine),
                             "Thông báo: Đề nghị sửa đơn. An đề nghị sửa đơn: đổi màu", engine)
        raw = {"severity": 1, "title": "Đã giao", "message": "Ca C-77 đã giao.", "params": {"orderCode": "C-77"}}
        self.assertEqual(notify_tts.speech_text(raw), "Thông báo: Đã giao. Ca đã giao.")

    def test_decor_symbols_are_not_read_as_nhan(self):
        for raw, spoken in (
            ("An đã bình luận: ***", "An đã bình luận:"),
            ("sửa **gấp** nhé", "sửa gấp nhé"),
            ("Ca của Ng*** V** A* đã giao.", "Ca của Ng V A đã giao."),
            ("### Ghi chú: làm lại (***)", "Ghi chú: làm lại"),
            ("Kích thước 2x3, 2 × 3. Thiết kế còn 2 giờ.", "Kích thước 2x3, 2 × 3. Thiết kế còn 2 giờ."),
        ):
            self.assertEqual(notify_tts.strip_symbols(raw), spoken, raw)
        item = {"severity": 1, "titleKey": "notifications.messages.orderCommentAdded.title",
                "messageKey": "notifications.messages.orderCommentAdded.message",
                "params": {"userName": "An", "orderNumber": "KH999.26001", "preview": "*** gấp ***"}}
        for engine in ("piper", "vieneu"):
            self.assertNotIn("*", notify_tts.speech_text(item, engine), engine)

    def test_list_notification_reads_without_nhan(self):
        # Thông báo "7 ca đang chờ bác sĩ duyệt thiết kế" ngày 10/12/2026: "·" bị đọc thành "nhân".
        msg = "\n".join([
            "• KH087.26126.B1 · Lê Văn A · BS Hằng · v2 · 52h57m",
            "• KH339.26019.A · Đỗ Thị B · BS Hoa · v1 · 9h11m",
            "• KH241.26678.F · Trần C · BS Hoa · v1 · 36h09m",
        ])
        item = {"severity": 2, "title": "7 ca đang chờ bác sĩ duyệt thiết kế", "message": msg}
        expected = ("Cảnh báo: 7 ca đang chờ bác sĩ duyệt thiết kế. Lê Văn A, bác sĩ Hằng, bản 2, 52 giờ 57 phút. "
                    "Đỗ Thị B, bác sĩ Hoa, bản 1, 9 giờ 11 phút. Trần C, bác sĩ Hoa, bản 1, 36 giờ 9 phút. "
                    "Vui lòng kiểm tra.")
        self.assertEqual(notify_tts.speech_text(item, "piper"), expected)
        self.assertEqual(notify_tts.speech_text(item, "vieneu"), expected)
        self.assertEqual(notify_tts.strip_symbols("Phôi ZR-98 v2.1, BS999 còn 3.5m"), "Phôi ZR-98 v2.1, BS999 còn 3.5m")

    def test_split_sentences_keeps_short_lead_with_next(self):
        self.assertEqual(notify_tts.split_sentences(
            "Cảnh báo: lỗi. Máy phay số 2 dừng giữa chừng khi đang phay. Vui lòng kiểm tra."),
            ["Cảnh báo: lỗi. Máy phay số 2 dừng giữa chừng khi đang phay.", "Vui lòng kiểm tra."])
        self.assertEqual(notify_tts.split_sentences("   "), [])

    def run_speak(self, opts, state="ready", synth_ok=True, piper_ok=True, play_ok=True):
        played, texts = [], []

        def synth_vieneu(text, voice=""):
            texts.append(("vieneu", text))
            return (b"\x00\x10", 24000) if synth_ok else None

        def synth_piper(text, voice=""):
            texts.append(("piper", text))
            return (b"\x00\x20", 22050) if piper_ok else None

        def play(chunks, rate, device="", timeout=180):
            played.append((b"".join(chunks), rate, device))
            return play_ok

        with mock.patch.object(notify_tts, "vieneu_status", return_value={"state": state}), \
                mock.patch.object(notify_tts, "synth_vieneu", synth_vieneu), \
                mock.patch.object(notify_tts, "synth_piper", synth_piper), \
                mock.patch.object(notify_tts.kiosk_audio, "play", play):
            result = notify_tts.speak("Câu thứ nhất đủ dài để đứng riêng. Câu thứ hai cũng đủ dài.", opts)
        return result, played, texts

    def test_vieneu_reads_sentence_by_sentence(self):
        result, played, texts = self.run_speak({"engine": "auto", "device": "plughw:0,3"})
        self.assertEqual((result, played), ("vieneu", [(b"\x00\x10" * 2, 24000, "plughw:0,3")]))
        self.assertEqual([t for _, t in texts],
                         ["Câu thứ nhất đủ dài để đứng riêng.", "Câu thứ hai cũng đủ dài."])

    def test_auto_falls_back_to_piper(self):
        for kwargs in ({"state": "loading"}, {"state": "down"}, {"synth_ok": False}):
            result, played, _ = self.run_speak({"engine": "auto"}, **kwargs)
            self.assertEqual((result, played[0][1]), ("piper", 22050), kwargs)

    def test_vieneu_only_and_piper_only(self):
        self.assertEqual(self.run_speak({"engine": "vieneu", "wait": 0}, state="loading")[:2], ("", []))
        self.assertEqual([e for e, _ in self.run_speak({"engine": "piper"})[2]], ["piper"])

    def test_failures_return_empty(self):
        self.assertEqual(self.run_speak({"engine": "piper"}, piper_ok=False)[0], "")  # chưa cài Piper
        self.assertEqual(self.run_speak({"engine": "auto"}, play_ok=False)[0], "")  # aplay lỗi (không có loa)


class NotifyEndpoint(unittest.TestCase):
    def setUp(self):
        self.conf = write_conf('NOTIFY_ENABLED="yes"\n')
        self.old_conf, ctl.CONF = ctl.CONF, self.conf
        self.spoken = []
        notifier = ctl.Notifier(speak=lambda what, *_: self.spoken.append(notify_tts.speech_text(what)) or True)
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
        self.assertEqual(self.post("/notify", {"items": items}), {"accepted": 1, "ids": [7]})
        deadline = time.time() + 2
        while not self.spoken and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.spoken, ["Cảnh báo: Ca mới. m. Vui lòng kiểm tra."])
        self.assertEqual(self.get("/pendingNotifs")["items"], items)
        deadline = time.time() + 2
        while self.get("/speaking")["speaking"] and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.get("/speaking"), {"speaking": False})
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