#!/usr/bin/env python3
"""Cổng phát tiếng của máy kiosk: liệt kê, công tắc tiếng HDMI, độ to và phát tiếng.

Chỉ dùng thư viện chuẩn của Python 3; aplay, amixer, alsactl là chương trình ngoài (gói alsa-utils).
"""
import array
import itertools
import math
import os
import re
import subprocess
import sys
import threading

# "card 0: PCH [HDA Intel PCH], device 3: HDMI 0 [SAMSUNG]"
APLAY_LINE = re.compile(r"^card (\d+): ([\w-]+) \[([^\]]*)\], device (\d+): (.*?) \[([^\]]*)\]")
DEVICE_RE = re.compile(r"^[A-Za-z0-9_.:=,-]{1,64}$")


def _run(args, **kwargs):
    """Chạy lệnh ALSA với ngôn ngữ C (đầu ra không bị dịch). Lỗi hay thiếu lệnh thì trả None."""
    kwargs.setdefault("timeout", 10)
    try:
        return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env={**os.environ, "LC_ALL": "C"}, **kwargs)
    except (OSError, subprocess.SubprocessError):
        return None


def parse_outputs(text):
    """Đầu ra của `aplay -l` -> danh sách cổng phát."""
    outputs = []
    hdmi_seen = {}  # thẻ -> số cổng HDMI đã gặp: công tắc IEC958 đánh số theo thứ tự này
    for line in text.splitlines():
        m = APLAY_LINE.match(line.strip())
        if not m:
            continue
        _, card, card_name, dev, name, label = m.groups()
        hdmi = "hdmi" in name.lower() or "hdmi" in card.lower()
        item = {"id": f"plughw:CARD={card},DEV={dev}", "card": card, "card_name": card_name,
                "name": name, "label": label, "hdmi": hdmi, "hdmi_index": None, "connected": None}
        if hdmi:
            item["hdmi_index"] = hdmi_seen.get(card, 0)
            hdmi_seen[card] = item["hdmi_index"] + 1
            # Cổng đang nối màn thì tên trong ngoặc là tên màn ("SAMSUNG"), không thì lặp lại tên cổng.
            if re.fullmatch(r"HDMI \d+", name):
                item["connected"] = label != name
        outputs.append(item)
    return outputs


def list_outputs(run=_run):
    result = run(["aplay", "-l"])
    if result is None or result.returncode != 0:
        return []
    return parse_outputs(result.stdout.decode(errors="replace"))


def find_output(device, outputs):
    return next((o for o in outputs if o["id"] == device), None)


def fallback_device(outputs):
    """Cổng đọc thay khi loa Bluetooth mất: HDMI đang nối màn hình, không có thì cổng mặc định."""
    return next((o["id"] for o in outputs if o["hdmi"] and o["connected"]), "")


def hdmi_switch(device, outputs, run=_run):
    """True/False: công tắc tiếng của cổng HDMI đang bật hay tắt. None: cổng này không có công tắc."""
    out = find_output(device, outputs)
    if not out or not out["hdmi"]:
        return None
    result = run(["amixer", "-c", out["card"], "sget", f"IEC958,{out['hdmi_index']}"])
    if result is None or result.returncode != 0:
        return None
    found = re.findall(r"\[(on|off)\]", result.stdout.decode(errors="replace"))
    return found[-1] == "on" if found else None


def set_hdmi_switch(device, on, outputs, run=_run, store=True):
    """Bật/tắt công tắc; store=True thì lưu lại (còn sau khi khởi động lại). False nếu không làm được."""
    out = find_output(device, outputs)
    if not out or not out["hdmi"]:
        return False
    result = run(["amixer", "-q", "-c", out["card"], "sset", f"IEC958,{out['hdmi_index']}",
                  "unmute" if on else "mute"])
    if result is None or result.returncode != 0:
        return False
    if store:
        run(["alsactl", "store", out["card"]])
    return True


def ensure_hdmi_on(device, run=_run):
    """Bật lại công tắc của cổng HDMI nếu đang tắt, trả về True khi vừa phải bật. WirePlumber tắt công tắc
    này mỗi lần khởi động (một lần đăng nhập SSH cũng đủ), nên bật lúc dịch vụ chạy thôi là chưa đủ."""
    outputs = list_outputs(run)
    if hdmi_switch(device, outputs, run) is not False:
        return False
    return set_hdmi_switch(device, True, outputs, run, store=False)


def apply_volume(pcm, percent):
    """Giảm độ to của PCM S16LE. Theo bình phương: tai nghe 50% là nhỏ đi rõ, không chỉ chút ít."""
    if percent >= 100:
        return pcm
    factor = (max(percent, 0) / 100) ** 2
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) // 2 * 2])
    if sys.byteorder == "big":
        samples.byteswap()
    samples = array.array("h", [int(s * factor) for s in samples])
    if sys.byteorder == "big":
        samples.byteswap()
    return samples.tobytes()


def chime(rate=22050):
    """Hai tiếng bíp ngắn, để thử cổng phát khi máy chưa có giọng đọc nào."""
    samples = array.array("h")
    for freq in (660, 880):
        for i in range(int(rate * 0.35)):
            fade = min(1.0, i / 500, (rate * 0.35 - i) / 500)
            samples.append(int(12000 * fade * math.sin(2 * math.pi * freq * i / rate)))
        samples.extend([0] * int(rate * 0.1))
    if sys.byteorder == "big":
        samples.byteswap()
    return samples.tobytes()


# Tài khoản chạy trình duyệt kiosk. Nhạc của trình duyệt đi qua PipeWire của tài khoản này và giữ cổng phát.
KIOSK_USER = os.environ.get("SMILELOG_TV_KIOSK_USER", "smilelog-tv")


def kiosk_pipewire(user=None):
    """(uid, gid, thư mục runtime) khi PipeWire của tài khoản kiosk đang chạy, không thì None."""
    try:
        import pwd
        pw = pwd.getpwnam(user or KIOSK_USER)
    except (ImportError, KeyError):
        return None
    runtime = f"/run/user/{pw.pw_uid}"
    return (pw.pw_uid, pw.pw_gid, runtime) if os.path.exists(os.path.join(runtime, "pipewire-0")) else None


def _aplay(chunks, rate, output, timeout, env=None, owner=None):
    """Một lần chạy aplay. Trả (thành công, thông báo lỗi của aplay)."""
    extra = {}
    if owner:  # chạy bằng tài khoản kiosk để nói chuyện với PipeWire của nó
        extra = {"user": owner[0], "group": owner[1], "extra_groups": []}
    try:
        proc = subprocess.Popen(["aplay", "-q", *output, "-r", str(rate), "-f", "S16_LE", "-t", "raw", "-"],
                                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                env=env or {**os.environ, "LC_ALL": "C"}, **extra)
    except (OSError, ValueError):
        return False, ""
    killer = threading.Timer(timeout, proc.kill)  # card âm thanh treo thì không để aplay nằm mãi
    killer.start()
    try:
        try:
            for pcm in chunks:
                proc.stdin.write(pcm)
                proc.stdin.flush()
            proc.stdin.close()
        except OSError:  # aplay đã thoát: lý do nằm trong stderr
            pass
        error = proc.stderr.read()
        proc.wait()
    finally:
        killer.cancel()
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        for stream in (proc.stdin, proc.stderr):
            try:
                stream.close()
            except OSError:
                pass
    return proc.returncode == 0, error.decode(errors="replace").strip()


def play(chunks, rate, device="", timeout=180, pipewire=kiosk_pipewire):
    """Phát các đoạn PCM S16LE một kênh qua một aplay (device trống = cổng mặc định).

    chunks được lấy dần, nên đoạn sau có thể còn đang tạo trong lúc đoạn trước đang phát.
    Cổng đang bận vì trình duyệt kiosk đang phát nhạc (qua PipeWire) thì đọc qua chính PipeWire đó, ra cùng
    chỗ với nhạc. Lỗi (sai cổng, cổng đang bận, quá giờ) thì trả False.
    """
    output = ["-D", device] if device else []
    if device.startswith("bluealsa"):
        # Loa không dây hay nuốt mất đầu câu khi vừa thức: đệm nửa giây im lặng ở hai đầu.
        silence = bytes(rate // 2 * 2)
        chunks = itertools.chain([silence], chunks, [silence])
    chunks = iter(chunks)
    sent = []  # aplay thoát ngay khi mở cổng lỗi: giữ lại đoạn đã đưa để đọc lại từ đầu

    def recorded():
        for pcm in chunks:
            sent.append(pcm)
            yield pcm

    ok, error = _aplay(recorded(), rate, output, timeout)
    if not ok and device and "busy" in error.lower():
        owner = pipewire()
        if owner:
            print("Cổng phát đang bận (trình duyệt đang phát tiếng): đọc qua PipeWire của kiosk", file=sys.stderr, flush=True)
            env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C",
                   "XDG_RUNTIME_DIR": owner[2], "PIPEWIRE_RUNTIME_DIR": owner[2]}
            ok, error = _aplay(itertools.chain(sent, chunks), rate, ["-D", "pipewire"], timeout, env, owner)
    if not ok:  # lỗi của aplay không chứa nội dung thông báo
        print(error[:300], file=sys.stderr, flush=True)
    return ok
