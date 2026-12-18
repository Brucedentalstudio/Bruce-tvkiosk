"""Kiểm tra trang Cài đặt và phần sau của nó: cổng phát tiếng, ghi cấu hình, mã PIN, API, dịch vụ VieNeu.

Chạy: python3 -m unittest discover -s smilelog-tv/tests
"""
import array
import importlib.machinery
import importlib.util
import json
import os
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
sys.modules.setdefault("grp", types.ModuleType("grp"))
if not hasattr(socketserver, "UnixStreamServer"):
    socketserver.UnixStreamServer = socketserver.TCPServer
sys.path.insert(0, ROOT)
import kiosk_admin  # noqa: E402
import kiosk_audio  # noqa: E402
import kiosk_bt  # noqa: E402
import kiosk_settings  # noqa: E402
import notify_tts  # noqa: E402


def load_script(name):
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_"), os.path.join(ROOT, name))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


ctl = load_script("smilelog-tv-control")
tts = load_script("smilelog-tv-tts")

# Đầu ra thật của `aplay -l` trên mini PC.
APLAY = """**** List of PLAYBACK Hardware Devices ****
card 0: PCH [HDA Intel PCH], device 0: ALC3234 Analog [ALC3234 Analog]
  Subdevices: 1/1
card 0: PCH [HDA Intel PCH], device 3: HDMI 0 [SAMSUNG]
  Subdevices: 1/1
card 0: PCH [HDA Intel PCH], device 7: HDMI 1 [HDMI 1]
card 0: PCH [HDA Intel PCH], device 8: HDMI 2 [HDMI 2]
"""
HDMI0 = "plughw:CARD=PCH,DEV=3"
MAC = "AA:BB:CC:11:22:33"
BT = kiosk_bt.device_id(MAC)


def done(stdout=b"", code=0):
    return types.SimpleNamespace(returncode=code, stdout=stdout, stderr=b"")


class Audio(unittest.TestCase):
    def test_outputs_and_hdmi_numbering(self):
        outputs = kiosk_audio.parse_outputs(APLAY)
        self.assertEqual([o["id"] for o in outputs], ["plughw:CARD=PCH,DEV=0", HDMI0,
                                                      "plughw:CARD=PCH,DEV=7", "plughw:CARD=PCH,DEV=8"])
        self.assertEqual([o["hdmi_index"] for o in outputs], [None, 0, 1, 2])
        self.assertEqual([o["connected"] for o in outputs], [None, True, False, False])
        for o in outputs:
            self.assertRegex(o["id"], kiosk_audio.DEVICE_RE)

    def test_switch_reads_and_sets_matching_iec958(self):
        calls = []

        def run(args, **_):
            calls.append(args)
            return done(b"Simple mixer control 'IEC958',1\n  Mono: Playback [off]\n")

        outputs = kiosk_audio.parse_outputs(APLAY)
        self.assertIs(kiosk_audio.hdmi_switch("plughw:CARD=PCH,DEV=7", outputs, run), False)
        self.assertEqual(calls[-1], ["amixer", "-c", "PCH", "sget", "IEC958,1"])
        self.assertTrue(kiosk_audio.set_hdmi_switch(HDMI0, True, outputs, run))
        self.assertEqual(calls[-2:], [["amixer", "-q", "-c", "PCH", "sset", "IEC958,0", "unmute"],
                                      ["alsactl", "store", "PCH"]])
        calls.clear()
        self.assertTrue(kiosk_audio.set_hdmi_switch(HDMI0, False, outputs, run, store=False))
        self.assertEqual(calls, [["amixer", "-q", "-c", "PCH", "sset", "IEC958,0", "mute"]])
        self.assertIsNone(kiosk_audio.hdmi_switch("plughw:CARD=PCH,DEV=0", outputs, run))
        self.assertFalse(kiosk_audio.set_hdmi_switch("", True, outputs, run))
        self.assertIsNone(kiosk_audio.hdmi_switch(HDMI0, outputs, lambda *a, **k: done(code=1)))

    def test_ensure_hdmi_on_only_touches_a_switch_that_is_off(self):
        for state, expected in ((b"off", True), (b"on", False)):
            calls = []

            def run(args, **_):
                calls.append(args)
                return done(APLAY.encode() if args[0] == "aplay" else b"  Mono: Playback [" + state + b"]\n")

            self.assertIs(kiosk_audio.ensure_hdmi_on(HDMI0, run), expected)
            self.assertEqual([c for c in calls if "sset" in c or c[0] == "alsactl"],
                             [["amixer", "-q", "-c", "PCH", "sset", "IEC958,0", "unmute"]] if expected else [])

    def test_volume(self):
        pcm = array.array("h", [1000, -1000, 32767]).tobytes()
        self.assertEqual(kiosk_audio.apply_volume(pcm, 100), pcm)
        self.assertEqual(list(array.array("h", kiosk_audio.apply_volume(pcm, 50))), [250, -250, 8191])

    def test_play_feeds_every_chunk_to_aplay(self):
        real_popen = subprocess.Popen
        got = os.path.join(tempfile.mkdtemp(), "pcm")
        seen = []

        def fake(args, **kwargs):
            seen.append(args)
            code = "import sys; open(sys.argv[1], 'wb').write(sys.stdin.buffer.read()); sys.exit(int(sys.argv[2]))"
            return real_popen([sys.executable, "-c", code, got, "0" if "plughw:0,3" in args else "1"], **kwargs)

        with mock.patch.object(kiosk_audio.subprocess, "Popen", fake):
            self.assertTrue(kiosk_audio.play(iter([b"ab", b"cd"]), 24000, "plughw:0,3"))
            with open(got, "rb") as f:
                self.assertEqual(f.read(), b"abcd")
            self.assertEqual(seen[0][:4], ["aplay", "-q", "-D", "plughw:0,3"])
            with mock.patch("sys.stderr"):
                self.assertFalse(kiosk_audio.play([b"ab"], 24000))  # aplay lỗi
            self.assertNotIn("-D", seen[1])  # trống = cổng mặc định
        shutil.rmtree(os.path.dirname(got))
        self.assertGreater(len(kiosk_audio.chime()), 20000)

    def test_busy_port_reads_through_kiosk_pipewire(self):
        # Trình duyệt đang phát nhạc qua PipeWire giữ cổng HDMI: aplay báo bận, đọc lại từ đầu qua PipeWire của kiosk.
        real_popen = subprocess.Popen
        got = os.path.join(tempfile.mkdtemp(), "pcm")
        seen = []

        def fake(args, **kwargs):
            owner = {k: kwargs.pop(k) for k in ("user", "group", "extra_groups") if k in kwargs}
            seen.append((args, owner, kwargs.get("env") or {}))
            if "pipewire" in args:
                code = "import sys; open(sys.argv[1], 'wb').write(sys.stdin.buffer.read())"
            else:  # mở cổng lỗi ngay, không đọc stdin
                code = "import sys; sys.stderr.write('aplay: main:850: audio open error: Device or resource busy'); sys.exit(1)"
            return real_popen([sys.executable, "-c", code, got], **kwargs)

        runtime = (999, 998, "/run/user/999")
        with mock.patch.object(kiosk_audio.subprocess, "Popen", fake), mock.patch("sys.stderr"):
            self.assertTrue(kiosk_audio.play(iter([b"ab", b"cd", b"ef"]), 24000, HDMI0, pipewire=lambda: runtime))
            with open(got, "rb") as f:
                self.assertEqual(f.read(), b"abcdef")
            self.assertEqual(seen[1][0][:4], ["aplay", "-q", "-D", "pipewire"])
            self.assertEqual(seen[1][1], {"user": 999, "group": 998, "extra_groups": []})
            self.assertEqual(seen[1][2]["PIPEWIRE_RUNTIME_DIR"], "/run/user/999")
            # Không có PipeWire của kiosk, hay lỗi khác "bận": không thử lại.
            seen.clear()
            self.assertFalse(kiosk_audio.play([b"ab"], 24000, HDMI0, pipewire=lambda: None))
            self.assertEqual(len(seen), 1)
        shutil.rmtree(os.path.dirname(got))


class Settings(unittest.TestCase):
    def test_only_known_keys_with_safe_values(self):
        clean, bad = kiosk_settings.validate({"NOTIFY_VOLUME": "70", "NOTIFY_VIENEU_VOICE": "Xuân Vĩnh",
                                              "DIM_START": "", "KHO_ROTATE_SEC": "0",
                                              "NOTIFY_AUDIO_DEVICE": HDMI0})
        self.assertEqual((len(clean), bad), (5, []))
        for key, value in (("MODE", "tv"), ("APP_URL", "https://x"), ("NOTIFY_VOLUME", "101"),
                           ("NOTIFY_VOLUME", 50), ("NOTIFY_ENABLED", 'yes"; reboot; "'),
                           ("NOTIFY_VIENEU_VOICE", "$(reboot)"), ("NOTIFY_VIENEU_VOICE", 'a"b'),
                           ("NOTIFY_AUDIO_DEVICE", "`id`"), ("DIM_START", "25:00"), ("DIM_START", "22:00\nX=1"),
                           ("NOTIFY_POLL_SEC", "5"), ("KHO_ROTATE_SEC", "-1")):
            self.assertEqual(kiosk_settings.validate({key: value})[0], {}, (key, value))
        self.assertEqual(kiosk_settings.validate("x"), ({}, ["*"]))

    def test_write_conf_keeps_everything_else(self):
        folder = tempfile.mkdtemp()
        path = os.path.join(folder, "conf")
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write('# ghi chú NOTIFY_VOLUME="1"\nMODE="full"\nNOTIFY_VOLUME="100"  # cũ\nNOTIFY_VOLUME="90"\n')
        kiosk_settings.write_conf(path, {"NOTIFY_VOLUME": "60", "NOTIFY_VIENEU_VOICE": "Trúc Ly"})
        with open(path, encoding="utf-8") as f:
            text = f.read()
        self.assertEqual(text, '# ghi chú NOTIFY_VOLUME="1"\nMODE="full"\nNOTIFY_VOLUME="60"\nNOTIFY_VOLUME="60"\n'
                               '\n# Đặt từ trang Cài đặt trên TV\nNOTIFY_VIENEU_VOICE="Trúc Ly"\n')
        self.assertEqual(os.listdir(folder), ["conf"])  # không để lại file tạm
        self.assertEqual(ctl.read_conf(path)["NOTIFY_VIENEU_VOICE"], "Trúc Ly")
        shutil.rmtree(folder)

    def test_pin(self):
        folder, now = tempfile.mkdtemp(), [1000.0]
        pin = kiosk_settings.Pin(os.path.join(folder, "pin"), clock=lambda: now[0])
        self.assertEqual((pin.is_set(), pin.check("")), (False, "ok"))
        self.assertFalse(pin.set("12"))
        self.assertFalse(pin.set("abcd"))
        self.assertTrue(pin.set("2468"))
        with open(pin.path, encoding="ascii") as f:
            self.assertNotIn("2468", f.read())
        self.assertEqual((pin.is_set(), pin.check("2468"), pin.check("")), (True, "ok", "wrong"))
        for _ in range(4):
            self.assertEqual(pin.check("0000"), "wrong")
        self.assertEqual(pin.check("0000"), "locked")
        self.assertEqual(pin.check("2468"), "locked")  # đang khoá thì mã đúng cũng chờ
        now[0] += 61
        self.assertEqual(pin.check("2468"), "ok")
        self.assertTrue(pin.set(""))
        self.assertFalse(pin.is_set())
        shutil.rmtree(folder)


class FakeActions:
    cli = "/usr/local/bin/smilelog-tv"

    def __init__(self):
        self.runs, self._mode = [], "full"

    def mode(self):
        return self._mode

    def modes(self):
        return ["tv", "full"]

    def run(self, action, mode=None):
        self.runs.append((action, mode))
        return True

    def _cli(self, *args):
        return "1144a51 05/12/2026 thử"


class FakeAudio:
    """Card âm thanh giả: công tắc HDMI giữ trong bộ nhớ."""

    def __init__(self):
        self.switch = {HDMI0: False}
        self.played, self.sets = [], []
        self.find_output, self.apply_volume, self.chime = (
            kiosk_audio.find_output, kiosk_audio.apply_volume, kiosk_audio.chime)

    def list_outputs(self):
        return kiosk_audio.parse_outputs(APLAY)

    def hdmi_switch(self, device, outputs):
        return self.switch.get(device)

    def set_hdmi_switch(self, device, on, outputs, store=True):
        self.sets.append((device, on, store))
        self.switch[device] = on
        return True

    def play(self, chunks, rate, device="", timeout=180):
        self.played.append(device)
        return True


class FakeBt:
    """Loa Bluetooth giả cho phần quản trị."""

    def __init__(self):
        self.up = self.online = True
        self.calls = []

    def adapter_present(self):
        return True

    def installed(self):
        return True

    def ready(self):
        return self.up

    def paired(self):
        return [{"mac": MAC, "id": BT, "name": "Loa xưởng", "connected": self.online}]

    def scan(self):
        return [{"mac": MAC, "name": "Loa xưởng"}]

    def pair(self, mac):
        self.calls.append(("pair", mac))
        return "" if self.online else "pair"

    def connect(self, mac):
        self.calls.append(("connect", mac))
        return self.online

    def forget(self, mac):
        self.calls.append(("forget", mac))
        return True

    def route(self, device, broken=False, retry_now=False):
        return device if self.online or not kiosk_bt.mac_of(device) else HDMI0


class AdminBase(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.conf = os.path.join(self.folder, "conf")
        with open(self.conf, "w", encoding="utf-8") as f:
            f.write(f'MODE="full"\nNOTIFY_ENABLED="no"\nNOTIFY_AUDIO_DEVICE="{HDMI0}"\n')
        self.actions, self.audio, self.units, self.spoken = FakeActions(), FakeAudio(), [], []
        self.bt = FakeBt()
        self.notifier = ctl.Notifier(speak=lambda what, opts: self.spoken.append((what, opts)) or "piper")
        self.admin = kiosk_admin.Admin(
            self.actions, self.notifier, lambda: ctl.read_conf(self.conf), self.conf, ctl.SETTING_DEFAULTS,
            kiosk_settings.Pin(os.path.join(self.folder, "pin")), audio=self.audio,
            start=lambda unit, command: self.units.append((unit, command)) or True, running=lambda unit: False,
            bt=self.bt)
        patch = mock.patch.object(kiosk_admin.notify_tts, "vieneu_status",
                                  return_value={"state": "down", "voices": []})
        patch.start()
        self.addCleanup(patch.stop)

    def tearDown(self):
        shutil.rmtree(self.folder)


class AdminTest(AdminBase):
    def test_config(self):
        c = self.admin.config()
        self.assertEqual(c["values"]["NOTIFY_ENABLED"], "no")
        self.assertEqual(c["values"]["NOTIFY_VIENEU_MODEL"], "nano")
        self.assertEqual(set(c["values"]), set(kiosk_settings.VALIDATORS))
        self.assertEqual([o["sound_on"] for o in c["outputs"]], [None, False, None, None])
        self.assertEqual((c["mode"], c["pin_set"], c["update_branch"], c["vieneu"]["state"]),
                         ("full", False, "main", "down"))
        json.dumps(c)

    def test_save_applies_sound_voices_and_mode_last(self):
        status, reply = self.admin.save({"values": {"NOTIFY_ENABLED": "yes", "NOTIFY_HDMI_SOUND": "yes",
                                                    "NOTIFY_AUDIO_DEVICE": HDMI0, "NOTIFY_VOLUME": "70"},
                                         "mode": "tv"})
        self.assertEqual((status, reply["changed"], reply["mode_switching"], reply["warnings"]),
                         (200, ["NOTIFY_ENABLED", "NOTIFY_VOLUME"], True, []))
        self.assertEqual(self.audio.sets, [(HDMI0, True, True)])
        self.assertEqual(self.units, [(kiosk_admin.VOICES_UNIT, [kiosk_admin.VOICES_CMD])])
        self.assertEqual(self.actions.runs, [("set", "tv")])
        self.assertEqual(ctl.read_conf(self.conf)["NOTIFY_VOLUME"], "70")

    def test_save_without_voice_changes_starts_nothing(self):
        self.assertEqual(self.admin.save({"values": {"DIM_START": ""}, "mode": "full"})[0], 200)
        self.assertEqual((self.units, self.actions.runs), ([], []))

    def test_save_is_all_or_nothing(self):
        with open(self.conf, encoding="utf-8") as f:
            before = f.read()
        for body in ({"values": {"NOTIFY_VOLUME": "70", "MODE": "x"}}, {"mode": "training"}, {"pin": "12"},
                     {"values": {"NOTIFY_VOLUME": "70"}, "pin": 1234}):
            self.assertEqual(self.admin.save(body)[0], 400, body)
        with open(self.conf, encoding="utf-8") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(self.admin.save([])[0], 400)

    def test_sound_test_keeps_the_switch_on_when_saved_settings_want_sound(self):
        self.assertTrue(self.admin.test({}, False)[1]["ok"])
        self.assertEqual(self.audio.sets, [(HDMI0, True, False)])

    def test_sound_test_unmutes_only_while_playing(self):
        with open(self.conf, "a", encoding="utf-8") as f:
            f.write('NOTIFY_HDMI_SOUND="no"\n')
        status, reply = self.admin.test({"values": {"NOTIFY_HDMI_SOUND": "yes", "NOTIFY_VOLUME": "40"}}, False)
        self.assertEqual((status, reply["ok"], reply["engine"], reply["muted"]), (200, True, "piper", False))
        self.assertEqual(self.audio.sets, [(HDMI0, True, False), (HDMI0, False, False)])
        what, opts = self.spoken[0]
        self.assertEqual((what, opts["engine"], opts["volume"], opts["device"], opts["wait"]),
                         (kiosk_admin.TEST_SENTENCE, "piper", 40, HDMI0, 0))

    def test_voice_test_uses_unsaved_choices(self):
        self.admin.test({"values": {"NOTIFY_ENGINE": "vieneu", "NOTIFY_VIENEU_VOICE": "Mai Anh",
                                    "NOTIFY_HDMI_SOUND": "no"}, "text": "  Câu thử  "}, True)
        what, opts = self.spoken[0]
        self.assertEqual((what, opts["engine"], opts["vieneu_voice"]), ("Câu thử", "vieneu", "Mai Anh"))
        self.assertEqual(self.audio.sets, [])
        self.assertEqual(self.admin.test({"values": {"NOTIFY_VOLUME": "999"}}, True)[0], 400)

    def test_busy_speaker(self):
        self.notifier.speak_lock = mock.Mock(acquire=mock.Mock(return_value=False))
        self.assertEqual(self.admin.test({}, False), (200, {"ok": False, "error": "busy"}))

    def test_restore_sound_waits_for_the_card(self):
        waits, real = [], self.audio.list_outputs
        self.audio.list_outputs = lambda: [] if len(waits) < 2 else real()
        self.audio.hdmi_switch = lambda device, outputs: False if outputs else None
        self.admin.restore_sound(wait=lambda: waits.append(1))
        self.assertEqual((len(waits), self.audio.sets), (2, [(HDMI0, True, True)]))

    def test_machine_commands(self):
        self.admin.update()
        self.admin.reboot()
        self.admin.install_voices()
        self.assertEqual([u for u, _ in self.units],
                         [kiosk_admin.UPDATE_UNIT, "smilelog-tv-reboot-now", kiosk_admin.VOICES_UNIT])
        self.assertEqual(self.units[0][1], [FakeActions.cli, "update"])


class AdminBluetooth(AdminBase):
    def choose_speaker(self):
        kiosk_settings.write_conf(self.conf, {"NOTIFY_AUDIO_DEVICE": BT})

    def saved_device(self):
        return ctl.read_conf(self.conf)["NOTIFY_AUDIO_DEVICE"]

    def test_config_lists_speakers_only_while_the_service_runs(self):
        state = self.admin.config()["bluetooth"]
        self.assertEqual((state["adapter"], state["running"], state["devices"][0]["id"]), (True, True, BT))
        self.bt.up = False
        state = self.admin.config()["bluetooth"]
        self.assertEqual((state["running"], state["devices"]), (False, []))

    def test_commands(self):
        self.assertEqual(self.admin.bluetooth("scan", {})[1]["found"], [{"mac": MAC, "name": "Loa xưởng"}])
        self.assertEqual(self.admin.bluetooth("pair", {"mac": MAC.lower()}),
                         (200, {"ok": True, "error": "", "id": BT}))
        self.assertEqual(self.admin.bluetooth("connect", {"mac": MAC}), (200, {"ok": True}))
        for bad in ({}, {"mac": "x"}, {"mac": MAC + " && reboot"}, None):
            self.assertEqual(self.admin.bluetooth("pair", bad)[0], 400, bad)
        self.assertEqual(self.bt.calls, [("pair", MAC), ("connect", MAC)])
        self.bt.up = False
        self.assertEqual(self.admin.bluetooth("scan", {}), (200, {"ok": False, "error": "off"}))

    def test_one_command_at_a_time(self):
        with self.admin.bt_lock:
            self.assertEqual(self.admin.bluetooth("scan", {}), (200, {"ok": False, "error": "busy"}))

    def test_forgetting_the_speaker_in_use_returns_to_hdmi(self):
        self.assertEqual(self.admin.bluetooth("forget", {"mac": MAC})[1], {"ok": True, "device": HDMI0})
        self.choose_speaker()
        self.assertEqual(self.admin.bluetooth("forget", {"mac": MAC})[1], {"ok": True, "device": HDMI0})
        self.assertEqual(self.saved_device(), HDMI0)

    def test_turning_bluetooth_on_runs_the_installer(self):
        self.admin.save({"values": {"NOTIFY_BLUETOOTH": "yes"}})
        self.assertEqual([u for u, _ in self.units], [kiosk_admin.VOICES_UNIT])

    def test_sound_test_on_the_speaker(self):
        self.choose_speaker()
        self.assertTrue(self.admin.test({}, False)[1]["ok"])
        self.assertEqual((self.spoken[0][1]["device"], self.audio.sets), (BT, []))
        self.bt.online = False  # nghe thử không được lặng lẽ phát ra HDMI
        self.assertEqual(self.admin.test({}, False), (200, {"ok": False, "error": "bt-offline"}))
        self.assertEqual(len(self.spoken), 1)

    def test_startup_connects_the_speaker_and_gives_up_quietly(self):
        self.choose_speaker()
        waits = []
        self.admin.restore_sound(tries=3, wait=lambda: waits.append(1))
        self.assertEqual(waits, [])
        self.bt.online = False
        with mock.patch.object(kiosk_admin, "log") as log:
            self.admin.restore_sound(tries=3, wait=lambda: waits.append(1))
        self.assertEqual((len(waits), log.call_count, self.audio.sets), (3, 1, []))
        self.assertTrue(self.admin.apply_sound())


class NotifierBluetooth(unittest.TestCase):
    def read(self, route, speak_ok=lambda device: True, hdmi_sound=False):
        used, switched = [], []
        notifier = ctl.Notifier(
            speak=lambda what, opts: used.append(opts["device"]) or ("piper" if speak_ok(opts["device"]) else ""),
            keep_sound_on=lambda device: switched.append(device), route=route)
        with mock.patch.object(ctl, "log"):
            notifier._speak_all([{"id": "1"}], {"device": BT}, hdmi_sound)
        return used, switched

    def test_connected_speaker(self):
        self.assertEqual(self.read(lambda device, broken: device)[0], [BT])

    def test_lost_speaker_reads_on_hdmi_with_the_switch_on(self):
        self.assertEqual(self.read(lambda device, broken: HDMI0), ([HDMI0], [HDMI0]))

    def test_failed_playback_is_read_again_on_hdmi(self):
        used, _ = self.read(lambda device, broken: HDMI0 if broken else device, lambda device: device != BT)
        self.assertEqual(used, [BT, HDMI0])

    def test_wired_output_failure_is_not_repeated(self):
        used = []
        notifier = ctl.Notifier(speak=lambda what, opts: used.append(opts["device"]) or "",
                                keep_sound_on=lambda device: False, route=lambda device, broken: device)
        with mock.patch.object(ctl, "log"):
            notifier._speak_all([{"id": "1"}], {"device": HDMI0})
        self.assertEqual(used, [HDMI0])


class AdminEndpoint(AdminBase):
    def setUp(self):
        super().setUp()
        handler = ctl.make_handler(self.actions, "bi-mat", notifier=self.notifier, admin=self.admin)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def call(self, path, body=None, token="bi-mat", pin=None):
        headers = {"X-Smilelog-Token": token}
        if pin:
            headers["X-Smilelog-Pin"] = pin
        data = None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(urllib.request.Request(self.base + path, data=data, headers=headers),
                                        timeout=5) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.load(e)

    def test_token_and_pin_guard_every_command(self):
        for path, body in (("/config", None), ("/config", {}), ("/reboot", {}), ("/update", {}),
                           ("/test-sound", {}), ("/voices", {}), ("/bt-scan", {}), ("/bt-pair", {"mac": MAC}),
                           ("/bt-connect", {"mac": MAC}), ("/bt-forget", {"mac": MAC})):
            self.assertEqual(self.call(path, body, token="sai")[0], 403, path)
        self.assertEqual(self.call("/config", {"pin": "2468"}), (200, mock.ANY))
        for path, body in (("/config", None), ("/config", {}), ("/reboot", {}), ("/update", {}),
                           ("/test-voice", {}), ("/voices", {}), ("/bt-pair", {"mac": MAC})):
            self.assertEqual(self.call(path, body), (403, {"error": "pin", "state": "wrong"}), path)
        self.assertEqual(self.units, [])
        status, config = self.call("/config", pin="2468")
        self.assertEqual((status, config["pin_set"]), (200, True))
        self.assertEqual(self.call("/config", {"pin": ""}, pin="2468")[0], 200)
        self.assertEqual(self.call("/config")[0], 200)

    def test_bad_json_and_values(self):
        self.assertEqual(self.call("/config", b"khong-phai-json")[0], 400)
        self.assertEqual(self.call("/config", {"values": {"APP_URL": "x"}}),
                         (400, {"error": "invalid", "fields": ["APP_URL"]}))

    def test_no_admin_on_training_socket(self):
        handler = ctl.make_handler(self.actions, "", trusted=True)
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{server.server_address[1]}"
        self.assertEqual(self.call("/config")[0], 404)
        self.assertEqual(self.call("/reboot", {})[0], 404)
        server.shutdown()
        server.server_close()


class FakeModel:
    sample_rate = 24000

    def __init__(self):
        self.calls = []

    def list_preset_voices(self):
        return [("Trúc Ly — Nữ", "Trúc Ly")]

    def infer(self, text, **kwargs):
        if text == "hỏng":
            raise RuntimeError("model")
        self.calls.append((text, kwargs))
        return text


class TtsService(unittest.TestCase):
    def setUp(self):
        self.model = FakeModel()
        self.engine = tts.Engine("nano", load=lambda name: self.model, encode=lambda audio: audio.encode())
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), tts.make_handler(self.engine))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.address = ("127.0.0.1", self.server.server_address[1])

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_loading_then_ready(self):
        self.assertEqual(notify_tts.vieneu_status(self.address)["state"], "loading")
        self.assertIsNone(notify_tts.synth_vieneu("chào", address=self.address))
        with mock.patch.object(tts, "log"):
            self.engine.start()
        status = notify_tts.vieneu_status(self.address)
        self.assertEqual((status["state"], status["voices"]), ("ready", [["Trúc Ly — Nữ", "Trúc Ly"]]))
        self.assertEqual(notify_tts.synth_vieneu("Xin chào", "Trúc Ly", self.address), ("Xin chào".encode(), 24000))
        self.assertEqual(self.model.calls[-1], ("Xin chào", {"voice": "Trúc Ly"}))
        notify_tts.synth_vieneu("a", "Giọng lạ", self.address)
        self.assertEqual(self.model.calls[-1], ("a", {}))  # giọng không có: dùng mặc định
        with mock.patch.object(tts, "log") as log:
            self.assertIsNone(notify_tts.synth_vieneu("hỏng", address=self.address))
        self.assertNotIn("hỏng", log.call_args.args[0])  # không ghi nội dung câu
        self.assertIsNone(notify_tts.synth_vieneu("", address=self.address))

    def test_load_failure_and_service_down(self):
        engine = tts.Engine("turbo", load=lambda name: (_ for _ in ()).throw(MemoryError()))
        with mock.patch.object(tts, "log"):
            engine.start()
        self.assertEqual(engine.status()["state"], "error")
        self.assertEqual(notify_tts.vieneu_status(("127.0.0.1", 9))["state"], "down")

    def test_model_from_conf(self):
        folder = tempfile.mkdtemp()
        path = os.path.join(folder, "conf")
        self.assertEqual(tts.configured_model(path), "nano")
        with open(path, "w", encoding="utf-8") as f:
            f.write('# NOTIFY_VIENEU_MODEL="nano"\nNOTIFY_VIENEU_MODEL="turbo"\n')
        self.assertEqual(tts.configured_model(path), "turbo")
        shutil.rmtree(folder)


if __name__ == "__main__":
    unittest.main()
