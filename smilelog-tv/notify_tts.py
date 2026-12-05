#!/usr/bin/env python3
"""Đọc thông báo Smilelog thành tiếng bằng Piper TTS.

Port từ SmilelogNotificationBot (C#): NotificationLocalizer.cs đổi i18n key + Params
thành tiếng Việt, SpeechTemplates.json chọn mẫu câu theo mức độ Info/Warning/Alarm.
Chỉ dùng thư viện chuẩn của Python 3; Piper và aplay là chương trình ngoài (install.sh cài).
"""
import re
import shutil
import subprocess
import sys

PIPER_MODEL_DIR = "/var/lib/smilelog-tv/piper"
DEFAULT_VOICE = "vi_VN-vais1000-medium"
LENGTH_SCALE = 1.3  # >1 nói chậm lại, như bản C#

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


def _param_value(key, value):
    s = "" if value is None else str(value)
    if key.lower() == "jobtype":
        return JOB_TYPE_LABELS.get(s, s)
    if key.lower() == "duedate":
        return _spoken_date(s)
    if key.lower() == "material":
        return MATERIAL_LABELS.get(s, s)
    return s


def resolve(key, params):
    """i18n key + Params -> tiếng Việt; thiếu param hoặc key lạ thì trả None (gọi dùng Title gốc)."""
    if not key or key not in LOCALE:
        return None
    text = LOCALE[key]
    for k, v in (params or {}).items():
        text = text.replace("{" + k + "}", _param_value(k, v))
    # Còn {placeholder} nghĩa là thiếu tham số: đọc nguyên sẽ tệ hơn Title tiếng Anh gốc.
    return None if PLACEHOLDER.search(text) else text


def speech_text(item):
    """Một thông báo -> câu cần đọc. item: dict id/title/message/severity/titleKey/messageKey/params."""
    severity = SEVERITY_NAMES.get(item.get("severity"), "Info")
    template = TEMPLATES[severity]
    title = resolve(item.get("titleKey"), item.get("params")) or item.get("title") or ""
    message = resolve(item.get("messageKey"), item.get("params")) or item.get("message") or ""
    return template.replace("{Title}", title).replace("{Message}", message)


def speak(text, voice=DEFAULT_VOICE, device="", timeout=60):
    """Nói text qua Piper -> aplay (device trống = cổng mặc định). Lỗi thì trả False, không ném exception."""
    piper = shutil.which("piper")
    if not piper:
        return False
    model = f"{PIPER_MODEL_DIR}/{voice}.onnx"
    try:
        # subprocess.run tự giết tiến trình khi quá giờ, không để Piper treo lại.
        synth = subprocess.run(
            [piper, "--model", model, "--length-scale", str(LENGTH_SCALE), "--output-raw"],
            input=text.encode("utf-8"), timeout=timeout,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        if synth.returncode != 0 or not synth.stdout:
            return False
        output = ["-D", device] if device else []
        play = subprocess.run(["aplay", "-q", *output, "-r", "22050", "-f", "S16_LE", "-t", "raw", "-"],
                              input=synth.stdout, timeout=timeout * 2,
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        if play.returncode != 0:  # lỗi của aplay (sai cổng, cổng đang bận) không chứa nội dung thông báo
            print(play.stderr.decode(errors="replace").strip()[:300], file=sys.stderr, flush=True)
        return play.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False