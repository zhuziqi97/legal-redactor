"""Recover independently recognized people in correspondence mentions."""

import re
from collections import Counter

from .case_context import MASKED_MARK
from .case_fields import typical_name_form
from .case_profile import QWEN_REASONS


MAIL = r"(?:电子)?邮件|电子函件"
MAIL_CUE = re.compile(MAIL)
MAIL_END = rf"(?:{MAIL})(?!系统|平台|服务器|地址|客户端|程序)"
FULL_DATE = r"\d{4}年\d{1,2}月\d{1,2}日"
SENDER_LEAD = re.compile(
    r"(?:[\r\n，,；;。！？：:、［【（(“「 ]|发明人|证人|代理人|提交了|提供的|都是|并|及|或|由|在|从|的|\d日)[ \t]*$"
)
SENDER_TAIL = re.compile(
    rf"(?:(?:于|在)?{FULL_DATE})?(?:从其邮箱)?(?:转发(?:给)?|发送(?:给)?|发给|寄给|回复(?:给)?|抄送)"
    rf"[^，,；;。！？：:\r\n\f]{{0,22}}?{MAIL_END}"
)
RECIPIENT_LEAD = re.compile(r"(?:发给|发送给|转发给?|寄给|抄送|回复|给|与|或|、)[ \t]*$")
RECIPIENT_TAIL = re.compile(
    rf"(?:的(?:来往|往来)?|自\d{{4}}年至\d{{4}}年的(?:来往|往来)){MAIL_END}"
)
MAIL_OPENING = re.compile(
    rf"(?:{MAIL})(?:正文)?(?:中)?(?:显示|记载|写道)[：:][ \t]*[“「\"](?:您好[，,]|你好[，,])?[ \t]*$"
)
ASCII_HANDLE_LEFT = re.compile(r"[A-Za-z0-9_@./+-]")
ASCII_HANDLE_RIGHT = re.compile(r"[A-Za-z_@./+-]")


def confirmed_correspondents(text, hits, predicted):
    """Require a registered name or two independently selected model mentions."""
    if not MAIL_CUE.search(text):
        return set()
    observed = {(h.start, h.end) for h in predicted if h.kind == "person" and h.reason in QWEN_REASONS}
    counts = Counter()
    for hit in hits:
        if hit.kind != "person":
            continue
        value = hit.value(text)
        if not (re.fullmatch(r"[一-鿿]{2,4}", value) and typical_name_form(value) and not MASKED_MARK.search(value)):
            continue
        if hit.priority >= 95 and not hit.needs_context:
            counts[value] += 2
        elif (hit.start, hit.end) in observed:
            counts[value] += 1
    return {value for value, n in counts.items() if n >= 2}


def correspondence_mention(text, a, b):
    if (a > 0 and ASCII_HANDLE_LEFT.match(text, a - 1)
            or ASCII_HANDLE_RIGHT.match(text, b)):
        return False
    left = text[max(0, a - 32):a]
    limit = min(len(text), b + 60)
    return (
        (a == 0 or SENDER_LEAD.search(left)) and SENDER_TAIL.match(text, b, limit)
        or RECIPIENT_LEAD.search(left) and RECIPIENT_TAIL.match(text, b, limit)
        or text[b:b + 1] in {"，", ","} and MAIL_OPENING.search(left)
    )
