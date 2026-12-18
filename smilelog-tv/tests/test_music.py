"""Kiểm chế độ Nghe nhạc: đổi màn trong trình duyệt đang chạy để giữ tab nhạc, watchdog không đụng tab nhạc.

Chạy: python3 -m unittest discover -s smilelog-tv/tests
"""
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "smilelog-tv")
FUNCS = ["log", "bump", "in_work_hours", "desired_url", "in_app_screens", "music_available", "available_modes",
         "extension_id", "music_page_url", "valid_target", "music_target", "devtools_open", "show_mode_page",
         "recover_page", "cmd_watchdog"]

# curl giả cho cổng DevTools: /json/list đọc $T/list.json; /json/new ghi URL đã giải mã và trả id mới;
# /json/activate, /json/close chỉ ghi lại. Mọi lời gọi ghi vào $T/calls.
CURL = r"""#!/bin/bash
url="" method=GET
while [ $# -gt 0 ]; do
  case "$1" in
    -X) method=$2; shift 2 ;;
    -o|--max-time) shift 2 ;;
    -*) shift ;;
    *) url=$1; shift ;;
  esac
done
[ -f "$T/down" ] && exit 7
case "$url" in
  */json/list) cat "$T/list.json" ;;
  */json/new?*)
    [ "$method" = PUT ] || exit 22
    q=${url#*\?}
    printf '%b\n' "${q//%/\\x}" >>"$T/opened"
    echo '{"id": "NEWTAB0000000000000000000000000"}' ;;
  */json/activate/*|*/json/close/*) echo "${url#*/json/}" >>"$T/calls" ;;
  *) exit 7 ;;
esac
"""

MUSIC = "AAAA0000000000000000000000000001"
KHO = "BBBB0000000000000000000000000002"
EXTRA = "CCCC0000000000000000000000000003"
EXT_ID = "abcdefghijklmnopabcdefghijklmnop"


def page(tid, url):
    return {"id": tid, "type": "page", "url": url}


def functions(names=FUNCS):
    with open(SCRIPT, encoding="utf-8") as f:
        src = f.read()
    out = []
    for name in names:
        m = (re.search(r"^%s\(\) \{[^\n]*\}$" % name, src, re.M)
             or re.search(r"^%s\(\) \{\n.*?^\}$" % name, src, re.S | re.M))
        assert m, name
        out.append(m.group(0))
    return "\n".join(out)


class Music(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp()
        bin_dir = os.path.join(self.t, "bin")
        os.mkdir(bin_dir)
        for name, body in (("curl", CURL), ("logger", "#!/bin/sh\n")):
            p = os.path.join(bin_dir, name)
            with open(p, "w") as f:
                f.write(body)
            os.chmod(p, 0o755)
        self.ext = os.path.join(self.t, "extension")
        os.mkdir(self.ext)
        open(os.path.join(self.ext, "music.html"), "w").close()
        self.state = os.path.join(self.t, "state")
        os.mkdir(self.state)
        self.env = dict(os.environ, T=self.t, PATH=bin_dir + ":" + os.environ["PATH"])

    def tearDown(self):
        shutil.rmtree(self.t)

    def pages(self, *items, sw=True):
        targets = list(items)
        if sw:
            targets.append({"id": "SW", "type": "service_worker",
                            "url": "chrome-extension://%s/background-0123456789ab.js" % EXT_ID})
        with open(os.path.join(self.t, "list.json"), "w") as f:
            json.dump(targets, f)

    def register(self, tid):
        with open(os.path.join(self.state, "music-target"), "w") as f:
            f.write(tid + "\n")

    def bash(self, body, mode="full", enable="yes"):
        prog = "\n".join([
            functions(),
            'restart_browser() { echo "restart: $*" >>"$T/calls"; }',
            "audio_route() { :; }",
            "STATE=%s; MUSIC_TARGET_FILE=$STATE/music-target; EXTENSION=%s" % (self.state, self.ext),
            "DEVTOOLS=http://127.0.0.1:9222; MEDIA_URL=http://127.0.0.1:9334/",
            "SAVER_URL=file:///saver.html; LOGIN_PATTERN=login; EXPECTED_PATH=/production-tv",
            "TV_URL='https://smilelog.vn/#/production-tv'; APP_URL='https://smilelog.vn/#/kho-viec'",
            "ENABLE_MUSIC=%s; MODE=%s" % (enable, mode),
            body,
        ])
        r = subprocess.run(["bash", "-euc", prog], env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    @staticmethod
    def _text(p):
        if not os.path.exists(p):
            return ""
        with open(p) as f:
            return f.read()

    def read(self, name):
        return self._text(os.path.join(self.t, name)).split()

    def target_file(self):
        return self._text(os.path.join(self.state, "music-target")).strip()

    def test_modes_list_music_only_when_enabled(self):
        self.assertEqual(self.bash("training_available() { false; }; media_available() { false; }; available_modes").split(),
                         ["tv", "full", "music"])
        self.assertEqual(self.bash("training_available() { false; }; media_available() { false; }; available_modes",
                                   enable="no").split(), ["tv", "full"])

    def test_extension_id_from_service_worker_or_path(self):
        self.pages()
        self.assertEqual(self.bash('extension_id "$(cat $T/list.json)"').strip(), EXT_ID)
        # Không có trình duyệt: tính như Chromium (SHA-256 đường dẫn thật, 0-9a-f -> a-p)
        want = "".join(chr(ord("a") + int(c, 16)) for c in hashlib.sha256(os.path.realpath(self.ext).encode()).hexdigest()[:32])
        self.assertEqual(self.bash("extension_id").strip(), want)
        self.assertEqual(self.bash("music_page_url").strip(), "chrome-extension://%s/music.html" % want)

    def test_switch_to_music_opens_music_tab_and_closes_others(self):
        self.pages(page(KHO, "https://smilelog.vn/#/kho-viec"), page(EXTRA, "https://x.example/3d"))
        self.bash("show_mode_page", mode="music")
        self.assertEqual(self.read("opened"), ["chrome-extension://%s/music.html" % EXT_ID])
        self.assertEqual(self.target_file(), "NEWTAB0000000000000000000000000")
        self.assertEqual(sorted(self.read("calls")), ["close/" + KHO, "close/" + EXTRA])

    def test_switch_to_music_brings_existing_tab_forward(self):
        self.pages(page(KHO, "https://smilelog.vn/#/kho-viec"), page(MUSIC, "https://www.youtube.com/watch?v=x"))
        self.register(MUSIC)
        self.bash("show_mode_page", mode="music")
        self.assertEqual(self.read("opened"), [])
        self.assertEqual(self.read("calls"), ["activate/" + MUSIC, "close/" + KHO])

    def test_leaving_music_keeps_music_tab(self):
        self.pages(page(MUSIC, "https://www.youtube.com/watch?v=x"), page(EXTRA, "https://www.youtube.com/popup"))
        self.register(MUSIC)
        self.bash("show_mode_page", mode="full")
        self.assertEqual(self.read("opened"), ["https://smilelog.vn/#/kho-viec"])  # dấu # đi qua nguyên vẹn
        self.assertEqual(self.read("calls"), ["close/" + EXTRA])

    def test_without_music_tab_switch_falls_back_to_restart(self):
        self.pages(page(KHO, "https://smilelog.vn/#/kho-viec"))
        self.register(EXTRA)  # tab nhạc cũ đã đóng (hoặc của lần mở trình duyệt trước)
        self.assertEqual(self.bash("show_mode_page && echo soft || echo restart", mode="tv").strip(), "restart")
        self.assertEqual(self.bash("show_mode_page && echo soft || echo restart", mode="music", enable="no").strip(),
                         "restart")
        self.assertEqual(self.read("opened"), [])
        open(os.path.join(self.t, "down"), "w").close()  # trình duyệt không chạy
        self.assertEqual(self.bash("show_mode_page && echo soft || echo restart", mode="music").strip(), "restart")

    def test_watchdog_in_music_mode_adopts_shown_page(self):
        self.pages(page(MUSIC, "https://www.youtube.com/"), page(KHO, "https://smilelog.vn/#/kho-viec"))
        self.bash("cmd_watchdog", mode="music")
        self.assertEqual(self.target_file(), MUSIC)
        self.assertEqual(self.read("calls"), [])  # không mở lại, không đóng gì

    def test_watchdog_in_music_mode_replaces_error_page(self):
        self.pages(page(KHO, "chrome-error://chromewebdata/"))
        self.bash("cmd_watchdog", mode="music")
        self.assertEqual(self.read("opened"), ["chrome-extension://%s/music.html" % EXT_ID])
        self.assertEqual(self.target_file(), "NEWTAB0000000000000000000000000")
        self.assertEqual(self.read("calls"), ["close/" + KHO])

    def test_watchdog_replaces_blocked_music_page(self):
        blocked = "chrome-extension://%s/music.html" % EXT_ID
        # Trang bị chặn: tiêu đề là địa chỉ. Lần đầu chờ (có thể đang tải), lần hai mở trang mới, đóng tab bị chặn,
        # kể cả khi tab đó đã được ghi là tab nhạc.
        self.pages({"id": MUSIC, "type": "page", "url": blocked, "title": blocked})
        self.register(MUSIC)
        self.bash("cmd_watchdog", mode="music")
        self.assertEqual(self.read("opened"), [])
        self.bash("cmd_watchdog", mode="music")
        self.assertEqual(self.read("opened"), [blocked])
        self.assertEqual(self.read("calls"), ["close/" + MUSIC])
        self.assertEqual(self.target_file(), "NEWTAB0000000000000000000000000")

    def test_watchdog_keeps_loaded_music_page(self):
        self.pages({"id": MUSIC, "type": "page", "url": "chrome-extension://%s/music.html" % EXT_ID, "title": "Nghe nhạc"})
        self.bash("cmd_watchdog; cmd_watchdog", mode="music")
        self.assertEqual(self.read("opened"), [])
        self.assertEqual(self.read("calls"), [])
        self.assertEqual(self.target_file(), MUSIC)

    def test_watchdog_ignores_music_tab_and_recovers_without_restart(self):
        self.register(MUSIC)
        # Màn TV ở trang đúng, tab nhạc phía sau: không làm gì.
        self.pages(page(KHO, "https://smilelog.vn/#/production-tv"), page(MUSIC, "https://www.youtube.com/"))
        self.bash("cmd_watchdog; cmd_watchdog", mode="tv")
        self.assertEqual(self.read("calls"), [])
        # Tab Smilelog mất, chỉ còn tab nhạc: hai lần liền thì mở lại Màn TV ở tab mới, giữ nhạc, không mở lại trình duyệt.
        self.pages(page(MUSIC, "https://www.youtube.com/"))
        self.bash("cmd_watchdog; cmd_watchdog", mode="tv")
        self.assertEqual(self.read("opened"), ["https://smilelog.vn/#/production-tv"])
        self.assertEqual(self.read("calls"), [])

    def test_watchdog_full_mode_without_music_restarts_as_before(self):
        self.pages(page(KHO, "https://other.example/"))
        self.bash("cmd_watchdog; cmd_watchdog", mode="full")
        self.assertEqual(self.read("calls")[:1], ["restart:"])


# Thiết bị PipeWire giả (giống pw-dump trên máy thật: card PCH số 0, đang ở Analog).
def audio_device(card="0", current="output:analog-stereo+input:analog-stereo", hdmi="yes"):
    names = [("off", "yes"), ("output:analog-stereo+input:analog-stereo", "yes"), ("output:analog-stereo", "yes"),
             ("output:hdmi-stereo+input:analog-stereo", hdmi), ("output:hdmi-stereo", hdmi),
             ("output:hdmi-stereo-extra1+input:analog-stereo", "no"), ("output:hdmi-stereo-extra1", "no")]
    return [{"id": 56, "type": "PipeWire:Interface:Device",
             "info": {"props": {"media.class": "Audio/Device", "api.alsa.card": card,
                                "device.name": "alsa_card.pci-0000_00_1f.3"},
                      "params": {"Profile": [{"index": 1, "name": current}],
                                 "EnumProfile": [{"index": i, "name": n, "available": a}
                                                 for i, (n, a) in enumerate(names)]}}},
            {"id": 52, "type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Audio/Sink"}}}]


class AudioRoute(unittest.TestCase):
    """Tiếng trình duyệt ra cùng cổng HDMI với giọng đọc: watchdog chuyển cấu hình card PipeWire của kiosk."""

    def setUp(self):
        self.t = tempfile.mkdtemp()
        bin_dir = os.path.join(self.t, "bin")
        os.mkdir(bin_dir)
        stubs = {
            # runuser -u USER -- lệnh...: chạy thẳng lệnh, ghi lại môi trường XDG_RUNTIME_DIR
            "runuser": '#!/bin/bash\nwhile [ "$1" != -- ]; do shift; done; shift; exec "$@"\n',
            "pw-dump": '#!/bin/bash\necho "XDG=$XDG_RUNTIME_DIR" >>"$T/env"; cat "$T/dump.json"\n',
            "wpctl": '#!/bin/bash\necho "$*" >>"$T/wpctl"\n',
            "logger": "#!/bin/sh\n",
        }
        for name, body in stubs.items():
            p = os.path.join(bin_dir, name)
            with open(p, "w") as f:
                f.write(body)
            os.chmod(p, 0o755)
        self.asound = os.path.join(self.t, "asound")
        os.mkdir(self.asound)
        os.symlink("card0", os.path.join(self.asound, "PCH"))
        self.run_dir = os.path.join(self.t, "run")
        os.makedirs(os.path.join(self.run_dir, str(os.getuid())))
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.bind(os.path.join(self.run_dir, str(os.getuid()), "pipewire-0"))
        self.env = dict(os.environ, T=self.t, PATH=bin_dir + ":" + os.environ["PATH"])

    def tearDown(self):
        self.sock.close()
        shutil.rmtree(self.t)

    def route(self, device="plughw:CARD=PCH,DEV=3", dump=None, browser_audio="notify"):
        with open(os.path.join(self.t, "dump.json"), "w") as f:
            json.dump(audio_device() if dump is None else dump, f)
        prog = "\n".join([
            functions(("log", "hdmi_profile", "audio_route")),
            "KIOSK_USER=$(id -un); ASOUND=%s; USER_RUN=%s" % (self.asound, self.run_dir),
            "NOTIFY_AUDIO_DEVICE=%s; BROWSER_AUDIO=%s" % (device, browser_audio),
            "audio_route",
        ])
        r = subprocess.run(["bash", "-euc", prog], env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        p = os.path.join(self.t, "wpctl")
        if not os.path.exists(p):
            return [], r.stderr
        with open(p) as f:
            return f.read().split("\n")[:-1], r.stderr

    def test_hdmi_notify_device_switches_card_to_hdmi_keeping_mic(self):
        calls, err = self.route()
        self.assertEqual(calls, ["set-profile 56 3"])
        self.assertIn("output:hdmi-stereo+input:analog-stereo", err)
        with open(os.path.join(self.t, "env")) as f:
            self.assertEqual(f.read().strip(), "XDG=%s/%d" % (self.run_dir, os.getuid()))

    def test_already_on_hdmi_does_nothing(self):
        self.assertEqual(self.route(dump=audio_device(current="output:hdmi-stereo"))[0], [])
        self.assertEqual(self.route(dump=audio_device(current="output:hdmi-stereo+input:analog-stereo"))[0], [])

    def test_card_by_number_and_second_hdmi_port(self):
        # DEV=7 là HDMI 2 (extra1): trên máy này cổng đó không cắm (available=no) nên không đổi.
        self.assertEqual(self.route(device="hw:0,7")[0], [])
        self.assertEqual(self.route(device="hw:0,3")[0], ["set-profile 56 3"])

    def test_left_alone_when_not_hdmi_or_disabled(self):
        for device in ("plughw:CARD=PCH,DEV=0", "default", "bluealsa", ""):
            self.assertEqual(self.route(device=device)[0], [], device)
        self.assertEqual(self.route(browser_audio="system")[0], [])
        self.assertEqual(self.route(dump=audio_device(hdmi="no"))[0], [])  # TV tắt: HDMI không có
        self.assertEqual(self.route(dump=audio_device(card="1"))[0], [])  # card khác

    def test_no_kiosk_pipewire_is_quiet(self):
        self.sock.close()
        os.remove(os.path.join(self.run_dir, str(os.getuid()), "pipewire-0"))
        self.assertEqual(self.route()[0], [])


if __name__ == "__main__":
    unittest.main()
