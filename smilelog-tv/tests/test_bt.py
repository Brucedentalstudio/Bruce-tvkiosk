"""Kiểm tra phần loa Bluetooth: đọc đầu ra bluetoothctl, ghép đôi, chọn cổng dự phòng (bluetoothctl giả)."""
import os
import subprocess
import sys
import unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)
import kiosk_audio  # noqa: E402
import kiosk_bt  # noqa: E402
import kiosk_settings  # noqa: E402

SPEAKER, PHONE, NEW = "AA:BB:CC:11:22:33", "AA:BB:CC:44:55:66", "AA:BB:CC:77:88:99"
HDMI = "plughw:CARD=PCH,DEV=3"
OUTPUTS = [{"id": "plughw:CARD=PCH,DEV=0", "hdmi": False, "connected": None},
           {"id": HDMI, "hdmi": True, "connected": True}]


class FakeCtl:
    """bluetoothctl giả: giữ trạng thái từng thiết bị."""

    def __init__(self):
        self.calls = []
        self.devices = {
            SPEAKER: {"name": "Loa xưởng", "icon": "audio-card", "paired": True, "connected": False},
            PHONE: {"name": "Điện thoại", "icon": "phone", "paired": True, "connected": False},
            NEW: {"name": "Loa mới", "icon": "audio-headset", "paired": False, "connected": False},
        }
        self.can_pair = self.can_connect = True

    def __call__(self, args, timeout=10):
        self.calls.append(list(args))
        words = [a for a in args if a not in ("--agent", "NoInputNoOutput")]
        if words[0] == "devices":
            only_paired = words[1:] == ["Paired"]
            return "".join(f"Device {mac} {d['name']}\n" for mac, d in self.devices.items()
                           if d["paired"] or not only_paired)
        if words[0] == "info":
            d = self.devices.get(words[1])
            if not d:
                return f"Device {words[1]} not available\n"
            return (f"Device {words[1]} (public)\n\tName: {d['name']}\n\tIcon: {d['icon']}\n"
                    f"\tPaired: {'yes' if d['paired'] else 'no'}\n"
                    f"\tConnected: {'yes' if d['connected'] else 'no'}\n")
        if words[0] == "pair" and self.can_pair:
            self.devices[words[1]]["paired"] = True
        if words[0] == "connect" and self.can_connect:
            self.devices[words[1]]["connected"] = True
        if words[0] == "remove":
            self.devices.pop(words[1], None)
        return ""

    def did(self, word):
        return [c for c in self.calls if word in c]


def bluetooth(ctl, ready=True, clock=lambda: 1000.0):
    return kiosk_bt.Bluetooth(ctl=ctl, sleep=lambda s: None, clock=clock, outputs=lambda: OUTPUTS,
                              ready=lambda: ready)


class Names(unittest.TestCase):
    def test_device_id_round_trip_and_settings_accept_it(self):
        device = kiosk_bt.device_id(SPEAKER)
        self.assertEqual(device, f"bluealsa:DEV={SPEAKER},PROFILE=a2dp")
        self.assertEqual(kiosk_bt.mac_of(device), SPEAKER)
        self.assertEqual(kiosk_settings.validate({"NOTIFY_AUDIO_DEVICE": device})[1], [])
        for other in ("", None, HDMI, "bluealsa:DEV=xx,PROFILE=a2dp", device + ";id", "bluealsa"):
            self.assertEqual(kiosk_bt.mac_of(other), "", other)

    def test_ctl_output_is_cleaned_and_a_hang_returns_nothing(self):
        result = mock.Mock(stdout=b"\x1b[0;94m[bluetooth]\x1b[0m# \r\n\x01Device AA\x02\n")
        with mock.patch.object(kiosk_bt.subprocess, "run", return_value=result) as run:
            self.assertEqual(kiosk_bt.run_ctl(["devices"]), "[bluetooth]# \nDevice AA\n")
            self.assertEqual(run.call_args.kwargs["timeout"], 10)
        with mock.patch.object(kiosk_bt.subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 10)):
            self.assertEqual(kiosk_bt.run_ctl(["devices"]), "")


class Services(unittest.TestCase):
    def test_ready_needs_both_services(self):
        for down, expected in (("", True), ("bluealsa.service", False), ("bluetooth.service", False)):
            run = lambda args, **_: mock.Mock(returncode=3 if args[-1] == down else 0)
            self.assertIs(kiosk_bt.service_running(run), expected, down)


class Speakers(unittest.TestCase):
    def setUp(self):
        self.ctl = FakeCtl()
        self.bt = bluetooth(self.ctl)

    def test_paired_lists_only_audio_devices(self):
        self.assertEqual(self.bt.paired(), [{"mac": SPEAKER, "id": kiosk_bt.device_id(SPEAKER),
                                             "name": "Loa xưởng", "connected": False}])

    def test_scan_offers_only_new_speakers(self):
        self.assertEqual(self.bt.scan(), [{"mac": NEW, "name": "Loa mới"}])
        self.assertEqual(self.ctl.did("scan"), [["--timeout", "12", "scan", "on"]])

    def test_pair_trusts_connects_and_closes_pairing(self):
        self.assertEqual(self.bt.pair(NEW), "")
        self.assertEqual(self.ctl.did("pair"), [["--agent", "NoInputNoOutput", "pair", NEW]])
        self.assertEqual(self.ctl.did("pairable"), [["pairable", "on"], ["pairable", "off"]])
        self.assertEqual(self.ctl.did("trust"), [["trust", NEW]])
        self.assertTrue(self.ctl.devices[NEW]["connected"])
        self.assertEqual(self.ctl.did("scan"), [])  # BlueZ còn nhớ thiết bị thì không tìm lại

    def test_pair_failures(self):
        self.ctl.can_pair = False
        self.assertEqual(self.bt.pair(NEW), "pair")
        self.assertEqual(self.ctl.did("trust"), [])
        self.ctl.can_pair, self.ctl.can_connect = True, False
        self.assertEqual(self.bt.pair(NEW), "connect")

    def test_forget(self):
        self.assertTrue(self.bt.forget(SPEAKER))
        self.assertEqual(self.ctl.did("remove"), [["remove", SPEAKER]])


class Route(unittest.TestCase):
    def setUp(self):
        self.ctl, self.now = FakeCtl(), [1000.0]
        self.bt = bluetooth(self.ctl, clock=lambda: self.now[0])
        self.device = kiosk_bt.device_id(SPEAKER)

    def test_wired_outputs_are_left_alone(self):
        self.assertEqual((self.bt.route(HDMI), self.bt.route("")), (HDMI, ""))
        self.assertEqual(self.ctl.calls, [])

    def test_connects_a_sleeping_speaker(self):
        self.assertEqual(self.bt.route(self.device), self.device)
        self.assertEqual(self.ctl.did("connect"), [["connect", SPEAKER]])
        self.assertEqual(self.bt.route(self.device), self.device)
        self.assertEqual(len(self.ctl.did("connect")), 1)  # đang nối thì không nối lại

    def test_unreachable_speaker_falls_back_to_hdmi_and_is_not_retried_at_once(self):
        self.ctl.can_connect = False
        self.assertEqual(self.bt.route(self.device), HDMI)
        self.now[0] += 30
        self.assertEqual(self.bt.route(self.device), HDMI)
        self.assertEqual(len(self.ctl.did("connect")), 1)
        self.now[0] += 31
        self.bt.route(self.device)
        self.assertEqual(len(self.ctl.did("connect")), 2)
        self.bt.route(self.device, retry_now=True)
        self.assertEqual(len(self.ctl.did("connect")), 3)

    def test_playback_failure_goes_straight_to_hdmi(self):
        self.assertEqual(self.bt.route(self.device, broken=True), HDMI)
        self.assertEqual(self.ctl.calls, [])

    def test_service_down_never_asks_bluetoothctl(self):
        self.assertEqual(bluetooth(self.ctl, ready=False).route(self.device), HDMI)
        self.assertEqual(self.ctl.calls, [])

    def test_fallback_without_a_screen_is_the_default_output(self):
        self.assertEqual(kiosk_audio.fallback_device(OUTPUTS[:1]), "")


class Play(unittest.TestCase):
    def test_wireless_speaker_gets_silence_around_the_sentence(self):
        sent = []
        proc = mock.Mock(returncode=0, **{"poll.return_value": 0, "stderr.read.return_value": b""})
        proc.stdin.write.side_effect = sent.append
        with mock.patch.object(kiosk_audio.subprocess, "Popen", return_value=proc):
            self.assertTrue(kiosk_audio.play([b"ab"], 24000, kiosk_bt.device_id(SPEAKER)))
            self.assertEqual(sent, [bytes(24000), b"ab", bytes(24000)])  # nửa giây, 2 byte mỗi mẫu
            sent.clear()
            kiosk_audio.play([b"ab"], 24000, HDMI)
            self.assertEqual(sent, [b"ab"])


if __name__ == "__main__":
    unittest.main()
