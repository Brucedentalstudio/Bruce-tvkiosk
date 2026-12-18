"""Kiểm chế độ Nghe nhạc: đổi màn trong trình duyệt đang chạy để giữ tab nhạc, watchdog không đụng tab nhạc.

Chạy: python3 -m unittest discover -s smilelog-tv/tests
"""
import hashlib
import json
import os
import re
import shutil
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


def functions():
    with open(SCRIPT, encoding="utf-8") as f:
        src = f.read()
    out = []
    for name in FUNCS:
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


if __name__ == "__main__":
    unittest.main()
