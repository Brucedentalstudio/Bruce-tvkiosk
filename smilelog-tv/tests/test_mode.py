"""Kiểm apply_mode của smilelog-tv: chế độ Đào tạo phải còn tự chạy sau khi khởi động lại.

Chạy: python3 -m unittest discover -s smilelog-tv/tests
"""
import os
import re
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "smilelog-tv")
FUNCS = ["log", "dm_unit", "dm_unit_path", "dm_boot_ok", "dm_boot_link", "dm_boot_unlink", "apply_mode"]

# systemctl giả, giống Debian: gdm.service "static" nên enable không làm gì, disable gdm3 xoá
# display-manager.service khi nó trỏ tới GDM. FragmentPath đi qua thư mục liên kết như /lib -> usr/lib của systemd cũ.
SYSTEMCTL = """#!/bin/bash
echo "$*" >>"$T/calls"
case "$1" in
  cat) [ "$2" = gdm3.service ] ;;
  show) echo "$T/lib/gdm.service" ;;
  disable)
    if [ -z "${KEEP_LINK:-}" ] && [[ "$*" == *gdm3.service* ]] && [ "$(readlink -f "$T/display-manager.service")" = "$(readlink -f "$T/lib/gdm.service")" ]; then
      rm -f "$T/display-manager.service"
    fi
    exit 0 ;;
  *) exit 0 ;;
esac
"""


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


class Mode(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp()
        bin_dir = os.path.join(self.t, "bin")
        os.mkdir(bin_dir)
        for name, body in (("systemctl", SYSTEMCTL), ("logger", "#!/bin/sh\n")):
            p = os.path.join(bin_dir, name)
            with open(p, "w") as f:
                f.write(body)
            os.chmod(p, 0o755)
        os.makedirs(os.path.join(self.t, "usr", "lib"))
        os.symlink("usr/lib", os.path.join(self.t, "lib"))
        self.gdm = os.path.join(self.t, "usr", "lib", "gdm.service")
        open(self.gdm, "w").close()
        self.link = os.path.join(self.t, "display-manager.service")
        self.calls = os.path.join(self.t, "calls")
        self.env = dict(os.environ, T=self.t, PATH=bin_dir + ":" + os.environ["PATH"],
                        SMILELOG_TV_DM_LINK=self.link)

    def bash(self, body):
        prog = "%s\nrestart_browser() { :; }\nshow_mode_page() { return 1; }\nDM_LINK=$SMILELOG_TV_DM_LINK\n%s\n" % (functions(), body)
        return subprocess.run(["bash", "-euc", prog], env=self.env, capture_output=True, text=True)

    def mode(self, mode):
        r = self.bash("MODE=%s\napply_mode" % mode)
        self.assertEqual(r.returncode, 0, r.stderr)

    def reloads(self):
        if not os.path.exists(self.calls):
            return 0
        with open(self.calls) as f:
            return sum(1 for line in f if line.strip() == "daemon-reload")

    def boot_ok(self):
        return self.bash('dm_boot_ok "$(dm_unit)"').returncode == 0

    def test_training_after_kiosk_survives_reboot(self):
        self.mode("training")
        self.mode("full")  # disable gdm3 xoá liên kết, như trên máy thật
        self.assertFalse(os.path.lexists(self.link))
        self.assertFalse(self.boot_ok())  # doctor báo LỖI nếu đang ở Đào tạo
        self.mode("training")
        self.assertEqual(os.path.realpath(self.link), os.path.realpath(self.gdm))
        self.assertTrue(self.boot_ok())

    def test_second_training_run_changes_nothing(self):
        self.mode("training")
        before = (os.readlink(self.link), self.reloads())
        self.mode("training")  # install.sh gọi lại apply
        self.assertEqual((os.readlink(self.link), self.reloads()), before)

    def test_kiosk_removes_link_even_if_disable_keeps_it(self):
        self.mode("training")
        self.env["KEEP_LINK"] = "1"  # systemctl disable không xoá liên kết trỏ tới gdm.service
        self.mode("full")
        self.assertFalse(os.path.lexists(self.link))

    def test_kiosk_removes_only_our_link(self):
        self.mode("training")
        os.remove(self.link)
        os.symlink(os.path.join(self.t, "lib", "gdm.service"), self.link)  # liên kết kiểu /lib/...
        r = self.bash('dm_boot_unlink "$(dm_unit)"')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.lexists(self.link))
        other = os.path.join(self.t, "lightdm.service")
        open(other, "w").close()
        os.symlink(other, self.link)
        self.mode("tv")
        self.assertEqual(os.readlink(self.link), other)


if __name__ == "__main__":
    unittest.main()
