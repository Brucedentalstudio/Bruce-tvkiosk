#!/usr/bin/env python3
"""Đọc thông báo Smilelog thành tiếng bằng VieNeu (smilelog-tv-tts) hoặc Piper.

Port từ SmilelogNotificationBot (C#): NotificationLocalizer.cs đổi i18n key + Params thành tiếng
Việt (nhãn vật liệu khác nhau theo engine), TtsTextNormalizer.cs đổi chữ VIẾT HOA cho VieNeu,
SpeechTemplates.json chọn mẫu câu theo mức độ. Chỉ dùng thư viện chuẩn của Python 3; Piper là
chương trình ngoài, VieNeu chạy trong dịch vụ riêng smilelog-tv-tts.
"""
import http.client
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import threading
import time
import unicodedata

import kiosk_audio

PIPER_MODEL_DIR = "/var/lib/smilelog-tv/piper"
DEFAULT_VOICE = "vi_VN-vais1000-medium"
PIPER_RATE = 22050
LENGTH_SCALE = 1.3  # >1 nói chậm lại, như bản C#
TTS_SOCKET = os.environ.get("SMILELOG_TV_TTS_SOCKET", "/run/smilelog-tv-tts/tts.sock")
VIENEU_WAIT_SEC = 120  # chọn "chỉ VieNeu" mà model còn đang nạp: chờ tối đa chừng này

# Mẫu câu theo mức độ (Settings/SpeechTemplates.json của bot C#)
TEMPLATES = {
    "Info": "Thông báo: {Title}. {Message}",
    "Warning": "Cảnh báo: {Title}. {Message}. Vui lòng kiểm tra.",
    "Alarm": "Báo động khẩn cấp: {Title}. {Message}. Yêu cầu xử lý ngay.",
}
SEVERITY_NAMES = {1: "Info", 2: "Warning", 3: "Alarm"}

# enum jobType -> nhãn tiếng Việt (vi.json "jobTypes")
JOB_TYPE_LABELS = {
    "Print3D": "In 3D",
    "Mill": "CNC 5 trục",
    "ModelPrint": "In model",
}

# enum material -> cách phiên âm cho Piper tiếng Việt-only (không đọc sai mã vật liệu)
MATERIAL_LABELS = {
    "Temporary": ",Răng tạm,",
    "SurgicalGuide": ",Máng hướng dẫn phẫu thuật,",
    "CoCr": ",Rôm cô-ban,",
    "CompositeCeramic": ",Nhựa lai sứ,",
    "Zirconia": ",Gi,cô,ni,a,",
    "PMMA": ",Pi,em,em,ây,",
    "TitanDisk": ",Ti tan,",
    "Premill": ",Prì miu,",
    "PEEK": ",Pê,e,e,ka,",
    "POM": ",Pi,âu,em,",
    "Model": ",",
    "Gingiva": ",Nướu,",
    "PIC": ",Pi,ai,xi,",
}

# VieNeu đọc được tiếng Anh: đưa từ thật, chữ viết tắt thì tách từng chữ cái.
MATERIAL_LABELS_VIENEU = {
    "Temporary": "Răng tạm",
    "SurgicalGuide": "Máng hướng dẫn phẫu thuật",
    "CoCr": "Cobalt Chrome",
    "CompositeCeramic": "Nhựa lai sứ",
    "Zirconia": "Zirconia",
    "PMMA": "P M M A",
    "TitanDisk": "Titan",
    "Premill": "Premill",
    "PEEK": "Peek",
    "POM": "P O M",
    "Model": "",
    "Gingiva": "Nướu",
    "PIC": "P I C",
}

# Chữ viết hoa vẫn đọc từng chữ cái; chữ viết hoa khác (tên bệnh nhân "NGUYỄN VĂN AN") đọc như từ thường.
SPELLED = {"CAD", "CAM", "CNC", "QC", "KCS", "STL", "PDF", "ID", "PMMA", "POM", "PIC"}
WORD = re.compile(r"[^\W\d_]+")

# i18n key -> mẫu tiếng Việt (vi.json "notifications.messages"), giống NotificationLocalizer.cs
LOCALE = {
    "notifications.messages.jobReady.title": "Công việc sản xuất đã sẵn sàng để nhận",
    "notifications.messages.jobReady.message": "{jobType} - {material} ({patientName}) đã sẵn sàng và đang chờ được nhận.",
    "notifications.messages.jobReadyNotTaken.title": "Công việc sản xuất đang chờ nhận quá lâu",
    "notifications.messages.jobReadyNotTaken.message": "{jobType} - {material} ({patientName}) đã sẵn sàng quá 25% thời lượng cho phép mà vẫn chưa có người nhận.",
    "notifications.messages.jobReadyNotTakenHalfway.title": "Công việc sản xuất vẫn chưa được nhận",
    "notifications.messages.jobReadyNotTakenHalfway.message": "{jobType} - {material} ({patientName}) đã sẵn sàng quá 50% thời lượng cho phép mà vẫn chưa có người nhận.",
    "notifications.messages.jobNearDeadlineInProgress.title": "Công việc sản xuất sắp đến hạn",
    "notifications.messages.jobNearDeadlineInProgress.message": "{jobType} - {material} ({patientName}) đã dùng hết 90% thời lượng cho phép và vẫn đang xử lý.",
    "notifications.messages.jobOverdue.title": "Công việc sản xuất quá hạn",
    "notifications.messages.jobOverdue.message": "{jobType} - {material} ({patientName}) đã quá hạn hoàn thành (hạn: {dueDate}).",
    "notifications.messages.jobErrorReported.title": "Có lỗi được báo cáo trên công việc sản xuất",
    "notifications.messages.jobErrorReported.message": "Có lỗi được báo cáo trên {jobType} - {material} ({patientName}): {reason}",
    "notifications.messages.jobTakenWithoutDisk.title": "Công việc đã nhận nhưng chưa gán phôi",
    "notifications.messages.jobTakenWithoutDisk.message": "{jobType} - {material} ({patientName}) đã được nhận nhưng vẫn chưa gán phôi.",
    "notifications.messages.diskLowStock.title": "Phôi sắp hết hàng",
    "notifications.messages.diskLowStock.message": "Phôi {diskCode} ({diskName}) sắp hết hàng: còn {quantity} (ngưỡng {threshold}).",
    "notifications.messages.diskAllocated.title": "Phôi đã được cấp cho bạn",
    "notifications.messages.diskAllocated.message": "Phôi {diskItemLabel} ({diskCode}) đã được cấp cho bạn.",
    "notifications.messages.diskUsedUpReported.title": "Báo cáo hết phôi",
    "notifications.messages.diskUsedUpReported.message": "Phôi {diskItemLabel} ({diskCode}) được báo cáo đã dùng hết và đang chờ xác nhận.",
    "notifications.messages.orderCommentAdded.title": "Bình luận mới trên đơn hàng",
    "notifications.messages.orderCommentAdded.message": "{userName} đã bình luận trên đơn {orderNumber}: {preview}",
    "notifications.messages.orderEditRequested.title": "Đề nghị sửa đơn",
    "notifications.messages.orderEditRequested.message": "{userName} đề nghị sửa đơn {orderNumber}: {preview}",
}

PLACEHOLDER = re.compile(r"\{[A-Za-z][A-Za-z0-9_]*\}")
DATE_FMT = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})(?:.*?(\d{1,2}):(\d{2})\s*(AM|PM))?$", re.IGNORECASE)


def _spoken_date(raw):
    """'7/1/2026 8:12 AM' (M/d/Y) -> 'ngày 1 tháng 7 năm 2026, lúc 8 giờ 12 phút sáng'."""
    m = DATE_FMT.match(str(raw).strip())
    if not m:
        return str(raw)
    month, day, year, hour, minute, ampm = m.groups()
    day, month, year = int(day), int(month), int(year)  # chuỗi vào theo M/d/Y của máy chủ en-US
    if hour is None:
        return f"ngày {day} tháng {month} năm {year}"
    hour, minute = int(hour), int(minute)
    if ampm and ampm.upper() == "PM" and hour != 12:
        hour += 12
    if ampm and ampm.upper() == "AM" and hour == 12:
        hour = 0
    period = "sáng" if hour < 12 else "chiều"
    hour12 = hour % 12 or 12
    minute_part = f" {minute} phút" if minute else ""
    return f"ngày {day} tháng {month} năm {year}, lúc {hour12} giờ{minute_part} {period}"


def _param_value(key, value, engine):
    s = "" if value is None else str(value)
    if key.lower() == "jobtype":
        return JOB_TYPE_LABELS.get(s, s)
    if key.lower() == "duedate":
        return _spoken_date(s)
    if key.lower() == "material":
        labels = MATERIAL_LABELS_VIENEU if engine == "vieneu" else MATERIAL_LABELS
        return labels.get(s, s)
    return s


def resolve(key, params, engine="piper"):
    """i18n key + Params -> tiếng Việt; thiếu param hoặc key lạ thì trả None (gọi dùng Title gốc)."""
    if not key or key not in LOCALE:
        return None
    text = LOCALE[key]
    for k, v in (params or {}).items():
        text = text.replace("{" + k + "}", _param_value(k, v, engine))
    # Còn {placeholder} nghĩa là thiếu tham số: đọc nguyên sẽ tệ hơn Title tiếng Anh gốc.
    return None if PLACEHOLDER.search(text) else text


def normalize(text):
    """Chữ VIẾT HOA từ 2 chữ cái trở lên -> Viết Hoa Đầu, để VieNeu không đánh vần. Giữ mã có số."""
    text = unicodedata.normalize("NFC", text)

    def near_digit(index, step):
        """Có số ngay cạnh, hoặc sau một dấu nối: mã như "ZR-98", "98/PMMA" giữ nguyên chữ hoa."""
        if 0 <= index < len(text) and text[index] in "-/._":
            index += step
        return 0 <= index < len(text) and text[index].isdigit()

    def fix(m):
        word = m.group(0)
        if (len(word) < 2 or not word.isupper() or word in SPELLED
                or near_digit(m.start() - 1, -1) or near_digit(m.end(), 1)):
            return word
        return word.capitalize()

    return WORD.sub(fix, text)


# Mã số ca: <mã phòng khám>.<năm + số thứ tự>[.<đợt>], ví dụ KH999.26001.A. Mã cũ có thể viết "KH 999".
CASE_CODE = re.compile(
    r"(?<![\w.])(?:(?:KH|BS|KL)\s?|[A-Z]{2,4})\d{1,5}\.\d{5,8}(?:\.[A-Z0-9]{1,5})?(?!\w)", re.IGNORECASE)
# Dọn chỗ trống sau khi bỏ mã, theo thứ tự.
TIDY = (
    (r"\(\s*\)", ""),                                    # ngoặc rỗng
    (r"·(?:\s*·)+", "·"),                                # "Thiết kế · <mã> · tên"
    (r"(^|[.!?:])\s*·", r"\1"),                          # câu mở đầu bằng "<mã> · "
    (r"(?<=[.!?])\s*(?:Ca|Đơn)(?=\s*(?:[.!?]|$))", ""),  # còn trơ chữ "Ca" của "... Ca <mã>"
    (r"\s*[:,·–-]+(?=\s*(?:[.!?]|$))", ""),              # "chưa xong: <mã>"
    (r"\s+(?=[,.:;!?)])", ""),
    (r"\.(?:\s*\.)+", "."),
    (r"\s{2,}", " "),
)


def strip_case_codes(text, params=None):
    """Bỏ mã số ca khỏi câu đọc: nghe đọc từng chữ số vừa dài vừa không ai nhớ. Popup không đổi."""
    original = text
    # Số đơn máy chủ gửi kèm: bỏ đúng chuỗi đó, kể cả khi không theo khuôn thường gặp.
    for key in ("orderNumber", "orderCode"):
        value = str((params or {}).get(key) or "").strip()
        if len(value) >= 3 and any(c.isdigit() for c in value):
            text = re.sub(rf"(?<![\w.]){re.escape(value)}(?!\.?\w)", "", text)
    text = CASE_CODE.sub("", text)  # mã nằm trong câu thô, bình luận, lý do
    if text == original:
        return text
    for pattern, replacement in TIDY:
        text = re.sub(pattern, replacement, text)
    return text.strip()


# Ký hiệu trang trí trong bình luận, lý do, tên bị che ("**gấp**", "Ng*** V**", "### Ghi chú"): giọng đọc
# đọc "*" thành "nhân", nên bỏ đi.
SYMBOLS = re.compile(r"[*#~`_|=^\\•●▪■□◆◇►▶★☆✓✔✗✘]+")
# Thông báo danh sách của máy chủ ("• KH087.26126.B1 · Lê Văn A · BS Hằng · v2 · 52h57m"): giọng đọc đọc
# dấu "·" là "nhân" (dấu nhân trong toán), "52h57m" và "v2" thành chữ cái rời. Đổi sang lời nói.
SPOKEN = (
    (r"\s*·\s*", ", "),                                              # "·" phân cách -> dấu phẩy
    (r"(?<![\w.])(\d{1,4})h(\d{1,2})m(?!\w)",
     lambda m: f"{int(m.group(1))} giờ {int(m.group(2))} phút"),     # 52h57m, 36h09m
    (r"(?<![\w.])(\d{1,4})h(?!\w)", r"\1 giờ"),                     # 9h
    (r"(?<![\w.])v(\d{1,3})(?![\w.])", r"bản \1"),                  # v2 -> bản 2
    (r"(?<![\w.])BS(?=\s+[^\W\d_])", "bác sĩ"),                       # BS Hằng -> bác sĩ Hằng
)
TIDY_SPOKEN = (
    (r"\(\s*\)", ""),
    (r",(?:\s*,)+", ","),
    (r"(^|[.!?:])\s*,", r"\1"),
    (r"\s*,\s*(?=[.!?:]|$)", ""),
    (r"\s+(?=[.:;!?)])", ""),
    (r"\(\s+", "("),
    (r"\.(?:\s*\.)+", "."),
    (r"\s{2,}", " "),
)


def strip_symbols(text):
    """Câu hiện trên màn hình -> câu dễ đọc: bỏ ký hiệu, mỗi dòng một câu, "·" thành dấu phẩy. Popup không đổi."""
    raw = text
    lines = [SYMBOLS.sub(" ", line).strip() for line in text.splitlines()]
    lines = [line for line in lines if line.strip(" ·,")]
    # Mỗi dòng của danh sách thành một câu, để giọng đọc ngắt nghỉ.
    text = " ".join(line if i == len(lines) - 1 or line[-1] in ".!?:;," else line + "."
                    for i, line in enumerate(lines))
    original = text
    for pattern, replacement in SPOKEN:
        text = re.sub(pattern, replacement, text)
    if text == original and "\n" not in raw and not SYMBOLS.search(raw):
        return raw  # không có gì để đổi: giữ nguyên, kể cả dấu ngắt nghỉ cố ý như ",Gi,cô,ni,a,"
    for pattern, replacement in TIDY_SPOKEN:
        text = re.sub(pattern, replacement, text)
    return text.strip()


def speech_text(item, engine="piper"):
    """Một thông báo -> câu cần đọc. item: dict id/title/message/severity/titleKey/messageKey/params."""
    severity = SEVERITY_NAMES.get(item.get("severity"), "Info")
    template = TEMPLATES[severity]
    params = item.get("params") if isinstance(item.get("params"), dict) else {}
    title = resolve(item.get("titleKey"), params, engine) or item.get("title") or ""
    message = resolve(item.get("messageKey"), params, engine) or item.get("message") or ""
    text = template.replace("{Title}", str(title)).replace("{Message}", str(message))
    text = strip_symbols(strip_case_codes(text, params))
    return normalize(text) if engine == "vieneu" else text


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self.unix_path = path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self.unix_path)
        self.sock = sock


def _connect(address, timeout):
    """address: đường dẫn socket unix, hoặc (host, port) khi chạy thử."""
    if isinstance(address, tuple):
        return http.client.HTTPConnection(*address, timeout=timeout)
    return _UnixConnection(address, timeout)


def vieneu_status(address=TTS_SOCKET, timeout=3):
    """{"state": "ready" | "loading" | "error" | "down", "voices": [...], "model": ...}."""
    conn = _connect(address, timeout)
    try:
        conn.request("GET", "/status")
        return json.loads(conn.getresponse().read())
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        return {"state": "down", "voices": []}
    finally:
        conn.close()


def synth_vieneu(text, voice="", address=TTS_SOCKET, timeout=90):
    """-> (PCM S16LE, tần số) hoặc None."""
    conn = _connect(address, timeout)
    try:
        body = json.dumps({"text": text, "voice": voice}).encode("utf-8")
        conn.request("POST", "/synth", body, {"Content-Type": "application/json"})
        response = conn.getresponse()
        pcm = response.read()
        if response.status != 200 or not pcm:
            return None
        return pcm, int(response.headers["X-Sample-Rate"])
    except (OSError, ValueError, TypeError, AttributeError, http.client.HTTPException):
        return None
    finally:
        conn.close()


def synth_piper(text, voice=DEFAULT_VOICE, timeout=60):
    """-> (PCM S16LE, tần số) hoặc None."""
    piper = shutil.which("piper")
    if not piper:
        return None
    try:
        # subprocess.run tự giết tiến trình khi quá giờ, không để Piper treo lại.
        synth = subprocess.run(
            [piper, "--model", f"{PIPER_MODEL_DIR}/{voice}.onnx", "--length-scale", str(LENGTH_SCALE),
             "--output-raw"],
            input=text.encode("utf-8"), timeout=timeout,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if synth.returncode != 0 or not synth.stdout:
        return None
    return synth.stdout, PIPER_RATE


def split_sentences(text, shortest=25):
    """Chia theo dấu câu; mẩu quá ngắn ("Cảnh báo:...") ghép với câu sau cho giọng đọc liền mạch."""
    parts = []
    for part in (p.strip() for p in re.split(r"(?<=[.!?…])\s+", text)):
        if not part:
            continue
        if parts and len(parts[-1]) < shortest:
            parts[-1] += " " + part
        else:
            parts.append(part)
    return parts


def stream_vieneu(text, voice=""):
    """-> (các đoạn PCM, tần số) hoặc None.

    Model Turbo trên máy yếu tạo tiếng chậm cỡ bằng lúc đọc: đọc từng câu, câu sau được tạo trong lúc
    câu trước đang phát, nên chỉ phải chờ câu đầu và chỗ ngắt nếu có cũng rơi vào giữa hai câu.
    """
    parts = split_sentences(text)
    first = synth_vieneu(parts[0], voice) if parts else None
    if first is None:
        return None
    ready = queue.Queue()

    def produce():
        for part in parts[1:]:
            audio = synth_vieneu(part, voice)
            if audio:
                ready.put(audio[0])
        ready.put(None)

    threading.Thread(target=produce, daemon=True).start()

    def chunks():
        yield first[0]
        while (pcm := ready.get()) is not None:
            yield pcm

    return chunks(), first[1]


def speak(what, opts):
    """Đọc một thông báo (dict) hoặc một câu (str). Trả về engine đã đọc, "" nếu không đọc được.

    opts: engine auto|vieneu|piper, piper_voice, vieneu_voice, device, volume, wait.
    auto: VieNeu khi sẵn sàng, không thì Piper. vieneu: chỉ VieNeu, model đang nạp thì chờ (tối đa wait giây).
    """
    choice = opts.get("engine", "auto")
    volume = opts.get("volume", 100)
    for engine in {"vieneu": ["vieneu"], "piper": ["piper"]}.get(choice, ["vieneu", "piper"]):
        if isinstance(what, dict):
            text = speech_text(what, engine)
        else:
            text = strip_symbols(what)
            text = normalize(text) if engine == "vieneu" else text
        if engine == "vieneu":
            status = vieneu_status()
            deadline = time.monotonic() + opts.get("wait", VIENEU_WAIT_SEC)
            while choice == "vieneu" and status.get("state") == "loading" and time.monotonic() < deadline:
                time.sleep(2)
                status = vieneu_status()
            if status.get("state") != "ready":
                continue
            audio = stream_vieneu(text, opts.get("vieneu_voice", ""))
        else:
            audio = synth_piper(text, opts.get("piper_voice") or DEFAULT_VOICE)
            audio = audio and ([audio[0]], audio[1])
        if audio is None:
            continue
        chunks, rate = audio
        quieter = (kiosk_audio.apply_volume(pcm, volume) for pcm in chunks)
        # Phát lỗi (sai cổng, không có loa) thì engine kia cũng sẽ lỗi: không thử lại.
        return engine if kiosk_audio.play(quieter, rate, opts.get("device", "")) else ""
    return ""
