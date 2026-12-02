"""Read the positions of labelled values, columns and chat speakers."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field, replace
import re

from .patterns import (
    _BANK_PREFIX, _EMAIL, _CASE_KIND, _CASE_NO, _LABELED_USCC, _PLATE, _USCC,
    _luhn_ok, _uscc_checksum_ok, structural_candidates,
)
from .case_profile import QwenRules
from .case_organizations import OFFICE_TYPE
from .suspects import COMPOUND_SURNAMES, _ORG_SUFFIX, has_surname, suspect_candidates

@dataclass(frozen=True)
class Hit:
    start: int
    end: int
    kind: str
    reason: str
    priority: int
    value_limit: int | None = None
    needs_context: bool = False
    identity_value: str | None = None

    def value(self, text):
        return text[self.start:self.end]


@dataclass(frozen=True)
class Passage:
    start: int
    end: int
    context: str = ""

    def value(self, text):
        return text[self.start:self.end]

    def project(self, start, end, kind, reason, priority):
        return Hit(self.start + start, self.start + end, kind, reason, priority)


@dataclass
class Layout:
    hits: list[Hit] = field(default_factory=list)
    free: list[Passage] = field(default_factory=list)
    sections: list[int] = field(default_factory=list)
    answers: list[tuple[tuple[int, int], tuple[int, int]]] = field(default_factory=list)
    speakers: dict[int, tuple[int, int]] = field(default_factory=dict)
    court_replies: list[Passage] = field(default_factory=list)
    csv_rows: list[tuple[int, int]] = field(default_factory=list)
    csv_cells: list[tuple[int, int]] = field(default_factory=list)
    csv_quote_splits: set[int] = field(default_factory=set)

    def within_csv_cell(self, start, end):
        row = bisect_left(self.csv_rows, (end,)) - 1
        if row < 0 or self.csv_rows[row][1] <= start:
            return True
        cell = bisect_right(self.csv_cells, (start, float("inf"))) - 1
        return (cell >= 0 and end <= self.csv_cells[cell][1]
                and start not in self.csv_quote_splits and end not in self.csv_quote_splits)

    def add_csv_record(self, text, start, end, cells):
        self.csv_rows.append((start, end))
        self.csv_cells.extend(cells)
        for a, b in cells:
            if a > start and text[a - 1] == '"':
                self.csv_quote_splits.update(m.start() + 1 for m in CSV_QUOTE_PAIR.finditer(text, a, b))


# Only one-to-one substitutions: every match remains in source coordinates.
WIDTH = str.maketrans("０１２３４５６７８９＋Ｘｘ－", "0123456789+Xx-")
PLATE_WIDTH = str.maketrans("ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ",
                            "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz")
MASK_SYMBOL = re.compile(r"[*＊×]{2,}")
NUMERIC_X_MASK = re.compile(r"[XxＸｘ]{2,}")
MASKED_EMAIL = re.compile(r"(?<![A-Za-z0-9._%+*＊×-])[A-Za-z0-9._%+*＊×-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
MASKED_ADDRESS_CORE = re.compile(
    r"(?:[*＊×]{2,}|[XxＸｘ]{2,})(?:区|县|街道|镇|乡|村|路|街|巷)"
    r"(?:[*＊×]{2,}|[XxＸｘ]{2,})(?:区|县|街道|镇|乡|村|路|街|巷)"
    r"(?:[ \t]*\d+(?:号|栋|室))*"
)
PLATE_PROVINCES = "京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼"
MASKED_PLATE_VALUE = re.compile(
    rf"(?<![A-Z0-9])([{PLATE_PROVINCES}][A-HJ-NP-Z][· \t]?[A-HJ-NP-Z0-9*＊×]{{4,7}}[挂学警港澳使领]?)(?![A-Z0-9*＊×])"
)
CREDIT_LABELS = {"统一社会信用代码", "纳税人识别号", "社会信用代码"}
REFERENCE_NUMBER = re.compile(
    r"(?:监控设备(?:编号|号)?|设备编号|设备号|信访编号)[ \t]*(?:[：:]|为|是)?[ \t]*"
    r"[A-Za-z0-9][A-Za-z0-9_-]*"
)
ARBITRATION_LEAD = re.compile(r".*?(?:仲裁委员会|仲裁委)(?:已)?(?:作出|出具|裁决|受理|的)[ \t]*")
PARALLEL_CASE = re.compile(
    r"(?P<first>(?P<prefix>[（(〔【]\d{4}[）)〕】][一-鿿0-9]{1,16}?(?:初|终|再|申|监|审|执|复|调|字第))\d+)"
    r"(?P<rest>(?:[、，][ \t]*\d+)+)号"
)
REFERENCE_ID_FIELDS = {"设备编号", "设备号", "流水号", "业务流水号", "交易流水号"}

FIELD_TYPES = {
    "姓名": "person", "被询问人": "person", "被讯问人": "person", "询问人": "person",
    "讯问人": "person", "记录人": "person", "法定代表人": "person", "经办人": "person",
    "联系人": "person", "签名": "person", "签字": "person", "签署人": "person", "签名人": "person", "签字人": "person", "甲方": "party", "乙方": "party",
    "甲方名称": "party", "乙方名称": "party", "单位名称": "organization",
    "债权人名称": "party", "房号": "address",
    "户名": "party", "账户名称": "party", "对方户名": "party", "交易对手": "party", "开户名": "party",
    "身份证号": "id_card", "身份证号码": "id_card", "公民身份号码": "id_card",
    "证件号码": "id_card", "证件号": "id_card", "手机号": "mobile", "手机号码": "mobile",
    "电话": "mobile", "联系电话": "mobile", "联系人电话": "mobile", "手机": "mobile", "联系方式": "mobile",
    "座机": "mobile", "电话号码": "mobile", "开户账号": "bank_account", "收款账号": "bank_account",
    "账号": "bank_account", "账户账号": "bank_account", "对方账号": "bank_account",
    "银行账号": "bank_account", "银行卡号": "bank_account", "账号尾号": "tail",
    "银行卡尾号": "tail", "尾号": "tail", "案号": "case_number",
    "住址": "address", "地址": "address", "送达地址": "address", "现住址": "address",
    "户籍地址": "address", "居住地址": "address", "住所": "address", "住所地": "address",
    "微信号": "social", "微信账号": "social", "微信昵称": "nickname",
    "昵称": "nickname", "联系人备注": "nickname", "发言者": "nickname", "通话方": "nickname",
    "交易日期": "keep", "交易时间": "keep", "日期": "keep", "时间": "keep",
    "金额": "keep", "交易金额": "keep", "借方发生额": "keep", "贷方发生额": "keep",
    "收入": "keep", "支出": "keep", "余额": "keep", "方向": "keep",
    "借贷方向": "keep", **dict.fromkeys(REFERENCE_ID_FIELDS, "keep"),
}
NAME = r"[\u3400-\u9fff]{2,6}(?:[·・][\u3400-\u9fff]{1,8})*"
ORG = r"公司|集团|事务所|分行|支行|中心|分校|工厂|研究院|协会|店|医院|委员会|合作社"
ORG_END = re.compile(r"(分公司|公司|集团|分行|支行|银行|分校|大学|学院|学校|医院|事务所|法院|检察院|"
                     r"委员会|政府|研究院|中心|协会|合作社|工厂|门店|店|平台|网|系)$")
TITLE = re.compile(r"[\u3400-\u9fff](?:总|经理|主任|老师|师傅|老板|律师)|[\u3400-\u9fff]某(?:[甲乙丙丁0-9]+)?")
ROLE = re.compile(r"甲方|乙方|原告|被告|询问人|被询问人|讯问人|被讯问人|记录人|法定代表人|经办人|本人|客户|客服|卖方|买方|负责人|联系人|证人|工作人员|民警|法官")
EMPTY = {"", "-", "—", "/", "无", "不详", "未提供", "未填写", "未记载", "未知", "同上"}
STRUCTURAL = {
    "id_card": "id_card", "mobile": "mobile", "landline": "mobile",
    "bank_account": "bank_account", "case_number": "case_number",
    "wechat_qq": "social", "email": "email",
}
LABEL = re.compile(
    r"(?<![A-Za-z0-9_])(" + "|".join(sorted(FIELD_TYPES, key=len, reverse=True)) + r")\s*[：:]"
)
CHAT = re.compile(r"^\s*(?:(?:\[)?(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}[ T]+)?\d{1,2}:\d\d(?::\d\d)?(?:\])?\s+)([^：:\n]{1,32})[：:]")
COURT_TURN = re.compile(r"^[ \t]*[\[【]([^\]】\r\n]{1,32})[\]】][ \t]*[：:]")
COURT_ROLE = r"审判长|审判员|人民陪审员|法官(?:助理)?|书记员|技术调查官|公诉人|辩护人|诉讼代理人|上诉人|被上诉人|被告人?|原告|申请人|被申请人|第三人|主持人"
COURT_ROLE_PREFIX = re.compile(rf"(?:{COURT_ROLE})(?=$|[ \t])")
HORIZONTAL = r"[^\S\r\n\f]"
SIGNING_ROLES = "|".join(rf"{HORIZONTAL}*".join(role) for role in
                         ("审判长", "审判员", "人民陪审员", "法官助理", "书记员"))
COURT_SIGNATURE = re.compile(
    rf"^({HORIZONTAL}*)({SIGNING_ROLES})(?:{HORIZONTAL}{{2,}}|\t+)"
    rf"([\u3400-\u9fff](?:[\u3400-\u9fff]|{HORIZONTAL})*?)\s*$"
)
SINGLE_SPACE_SIGNATURE = re.compile(rf"^({HORIZONTAL}*)({SIGNING_ROLES}) ([\u3400-\u9fff]{{2,4}}){HORIZONTAL}*$")
COURT_DECISION_END = re.compile(r"本(?:判决|裁定)为终审(?:判决|裁定)[。.]?")
COURT_SIGNING_DATE = re.compile(r"[0-9零〇○一二三四五六七八九]{4}年[0-9一二三四五六七八九十]{1,3}月[0-9一二三四五六七八九十]{1,3}日")
SIGNATURE_TITLE_END = re.compile(r"(?:法官|审判长|审判员|书记员)$")
MONEY_HAN = r"[零〇一二两三四五六七八九十百千万亿壹贰叁肆伍陆柒捌玖拾佰仟]+(?:点[零〇一二三四五六七八九]+)?[ \t]*元(?:整|[零一二三四五六七八九壹贰叁肆伍陆柒捌玖][角分])?"
HAN_AMOUNT = re.compile(rf"(?P<amount>(?:人民币[ \t]*)?{MONEY_HAN})(?=的(?:罚款|处罚|价款|费用|款项)|[，。；、！？\r\n]|$)")
PAYMENT_CONTEXT = re.compile(r"(?:罚款|罚金|赔偿|支付|给付|收取|退还|缴纳|罚处|金额[：:]?|价款[：:]?)[ \t\r\n]*(?:为|共|计)?[ \t]*$")
BARE_CHAT = re.compile(r"^\s*([^：:\n]{1,24})[：:]")
CHAT_HEADING = re.compile(r"^\s*(?:[【\[（#]+\s*)?(?:微信|聊天|通话)(?:记录|节录|摘录|内容)")
HEADING = re.compile(r"^\s*(?:[【\[（#]+\s*[^：:\n]{2,35}[】\]）]|#{1,6}\s+[^：:\n]+)\s*$")
MONTH_DAY = r"(?:0?[1-9]|1[0-2]){sep}(?:0?[1-9]|[12]\d|3[01])(?!\d)"
DATE_TIME = rf"(?:\d{{4}}(?:[-/.]{MONTH_DAY.format(sep='[-/.]')}|年{MONTH_DAY.format(sep='月')}日?)|\d{{1,2}}:\d\d(?::\d\d)?)"
NUMBER = r"(?:\d{1,3}(?:[,，]\d{3})+|\d+)(?:\.\d+)?"
AMOUNT_UNIT = r"(?:亿元|万元|元|%)"
AMOUNT_FIELD = re.compile(rf"(?:[￥¥]\s*)?[+−-]?{NUMBER}(?!\d|\.\d)\s*(?:{AMOUNT_UNIT})?|(?:人民币[ \t]*)?{MONEY_HAN}")
DATE_AMOUNT = re.compile(rf"(?<!\d)(?:{DATE_TIME}(?!\d)|\d{{4}}年|[￥¥]\s*{NUMBER}(?!\d|\.\d)|{NUMBER}\s*{AMOUNT_UNIT})")
CSV_CELL = re.compile(r'("(?:[^"]|"")*"|[^,"\r\n\f]*)(?=[,\r\n\f]|$)')
CSV_QUOTE_PAIR = re.compile(r'""')
RECORD_END = re.compile(r"\r\n|[\r\n\f]")
HANDLE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*")
FIELD_END = re.compile(r"[。；;！!？?\r\n|｜\t]")
NUMBER_GROUP = re.compile(r"[0-9xX*×]+(?:[ \t　－—-]+[0-9xX*×]+)*")
FIELD_JOIN = r"[ \t　－—-]"
FIELD_GROUP = re.compile(rf"[0-9xX*×]+(?:{FIELD_JOIN}+[0-9xX*×]+)*")
PHONE_VALUE = re.compile(rf"(?:(?:[+＋]|00)[0-9]{{1,3}}{FIELD_JOIN}*)?(?:[（(][0-9]{{1,5}}[）)]{FIELD_JOIN}*)?{FIELD_GROUP.pattern}")
INTERNATIONAL = re.compile(r"(?<![0-9A-Za-z])(?:\+|00)[0-9]{1,3}[ \t　－—-]*"
                           rf"(?:[（(][0-9]{{1,5}}[）)][ \t　－—-]*)?{NUMBER_GROUP.pattern}")
GROUPED_CARD = re.compile(r"\d{4}(?:[ \t　－—-]+\d{4}){3}(?:[ \t　－—-]+\d{3})?")
ADDRESS_CONTINUATION = re.compile(r"\s*(?:[\u3400-\u9fff]{1,8}(?:省|市|县|区|镇|乡|街道|路|街|巷|村)|\d+[A-Za-z]?(?:号|栋|楼|层|单元|室|房))")

BUILDING_UNIT = r"(?:号[ \t　]*)?(?:楼|栋|幢|座|单元)"
ADDRESS_UNIT = rf"(?:[0-9A-Za-z]+[ \t]*(?:{BUILDING_UNIT}|层|室|房)|\d+(?:[-－]\d+)?号|\d+#楼)"
ADDRESS_COMPONENT = rf"(?:{ADDRESS_UNIT}|[零〇一二两三四五六七八九十百]+(?:{BUILDING_UNIT}|层|室)|[东西南北中](?:区|楼|栋|座|单元))"
# An alphanumeric wing/room identifier can follow a numbered street entrance.
HOUSING_GAP = r"[ \t　]*"
ROOM_IDENTIFIER = rf"(?=[A-Za-z0-9东西南北-]{{1,12}}{HOUSING_GAP}(?:室|房))(?=[A-Za-z东西南北-]*[0-9])[A-Za-z0-9东西南北-]+{HOUSING_GAP}(?:室|房(?!屋|间))"
HOUSING_INDEX = r"(?:[A-Za-z]?\d+(?:[-－]\d+)?|[A-Za-z]|[东西南北中甲乙丙丁]|[零〇一二两三四五六七八九十百壹贰叁肆伍陆柒捌玖拾佰]+)"
LEVEL_INDEX = rf"(?:第{HOUSING_GAP})?{HOUSING_INDEX}{HOUSING_GAP}"
NUMBERED_LEVEL = rf"{LEVEL_INDEX}(?:号{HOUSING_GAP})?"
DOOR_NUMBER = rf"\d+(?:[-－]\d+)?{HOUSING_GAP}号(?!{HOUSING_GAP}(?:楼|栋|幢|座|单元))(?:{HOUSING_GAP}房(?!屋|间|产))?"
HOUSING_PARTS = (
    re.compile(rf"{NUMBERED_LEVEL}(?:栋|幢|座)|{LEVEL_INDEX}号{HOUSING_GAP}楼"),
    re.compile(rf"{NUMBERED_LEVEL}单元"),
    re.compile(rf"(?:地下)?{LEVEL_INDEX}(?:楼|层)"),
    re.compile(rf"{ROOM_IDENTIFIER}|{DOOR_NUMBER}|[东西南北中]户"),
)
BARE_ROOM = re.compile(rf"{HOUSING_GAP}\d{{1,6}}(?:[-－]\d+)?(?:{HOUSING_GAP}[东西南北](?=的|户|[，,。；;）)]|$))?(?=$|[，,。；;（）()\r\n]|房屋|的)")
HOUSING_START = re.compile(rf"(?<![0-9A-Za-z]){LEVEL_INDEX}(?:{BUILDING_UNIT}|层)")
MASKED_BUILDING = re.compile(r"[×＊*Xx某]+(?:号楼|栋|幢|座)")
MASKED_ROOM = re.compile(r"[×＊*Xx某]+(?:室|号)")
LIST_ROOM = re.compile(r"(?<![A-Za-z0-9])(?:[A-Za-z]?\d{2,6}(?:[-－]\d+)?)[ \t　]*室")
ROOM_JOIN = re.compile(r"[ \t　]*(?:、|及|与|和|以及)[ \t　]*")
SHARED_ROOM_NUMBER = re.compile(r"[A-Za-z]?\d{2,6}(?:[-－]\d+)?")
SHARED_ROOM_LIST = re.compile(rf"(?:{SHARED_ROOM_NUMBER.pattern}{ROOM_JOIN.pattern})+{LIST_ROOM.pattern}")
ROOM_LIST_START = re.compile(r"(?:房号(?:分别)?[为是：:]?|住在|搬入|到达|进入|交付|单元|楼层)[ \t　]*")
LAYOUT_COUNT = re.compile(r"[零一二两三四五六七八九十\d]+厅")
ROOM_NUMBER = r"(?:[0-9]{1,3}[-－]){0,2}[A-Za-z]?[0-9]{2,6}"
LABELED_ROOM = re.compile(rf"(?:房号|室号|房间号){HOUSING_GAP}(?:为|是|[：:])?{HOUSING_GAP}"
                          rf"(?P<value>{ROOM_NUMBER}(?:{HOUSING_GAP}室)?)(?=$|[，,。；;、）)\s]|的)")
BARE_LABELED_ROOM = re.compile(rf"[0-9０-９]{{1,6}}(?:{HOUSING_GAP}[室房])?")
NUMBERED_ROOM = re.compile(rf"(?<![0-9A-Za-z－.-])(?:[东西南北中]户)?{ROOM_NUMBER}{HOUSING_GAP}室")
ROOM_LEAD = re.compile(r"(?:单元|楼上|楼下|楼层|住在?|房间|入住|门牌)[ \t　]*$")
ROOM_USE = re.compile(r"(?:的)?(?:业主|住户|房屋|住客)")
ROOM_COUNT = re.compile(r"(?:共有?|合计|总计|计有)[ \t　]*$")


PROPERTY_CODE = re.compile(r"\d{1,3}[-－]\d{1,3}[-－]\d{2,5}")
ROOM_CODE_EDGE = re.compile(r"$|[\s，,。；;、（）()]|房屋|的|室")


def housing_end(text, start, *, anchored=True):
    """A room may end at the unit. A bare count of buildings alone identifies no room."""
    pos = end = start
    if anchored and (code := PROPERTY_CODE.match(text, start)) and ROOM_CODE_EDGE.match(text, code.end()):
        return code.end() + int(text.startswith("室", code.end()))
    count = 0
    last = -1
    for index, pattern in enumerate(HOUSING_PARTS):
        while pos < len(text) and text[pos] in " \t　" and count:
            pos += 1
        match = pattern.match(text, pos)
        if match:
            end = pos = match.end()
            last = index
            count += 1
    if last in (1, 2) and (room := BARE_ROOM.match(text, end)):
        return room.end()
    if last in (1, 2) and SHARED_ROOM_LIST.match(text, pos):
        return SHARED_ROOM_NUMBER.match(text, pos).end()
    if count >= 2 or anchored and last == 3:
        return end
    return start


def local_rooms(text, *, stage=QwenRules.LEGACY):
    """Supply individual room values from a label or a typed mention in this passage."""
    rooms_in_use = set()
    for field in LABELED_ROOM.finditer(text):
        if stage >= QwenRules.ROOM_LABEL_CONTEXT and BARE_LABELED_ROOM.fullmatch(field["value"]):
            continue
        yield field.span("value")
        rooms_in_use.add(field["value"])
    # Resolve typed room mentions within this prose passage. Repeat only the
    # same numbered room with its unit; a matching amount remains an amount.
    mentions = [room for room in NUMBERED_ROOM.finditer(text)
                if not LAYOUT_COUNT.match(text, room.end())
                and not ROOM_COUNT.search(text[max(0, room.start()-6):room.start()])]
    for room in mentions:
        if (ROOM_LEAD.search(text[max(0, room.start()-12):room.start()])
                or ROOM_USE.match(text, room.end()) or PROPERTY_CODE.match(room[0])
                or room[0][1:2] == "户"):
            rooms_in_use.add(room[0])
    for room in mentions:
        if room[0] in rooms_in_use:
            yield room.span()


def prose_rooms(text):
    """Offer actual values within one prose passage; leave conjunctions and masks in place."""
    end = 0
    for start in HOUSING_START.finditer(text):
        if start.start() < end:
            continue
        if start[0][0] in "Xx" and MASKED_BUILDING.fullmatch(start[0]):
            continue
        end = housing_end(text, start.start(), anchored=False)
        # A standalone chain needs a unit/door identifier. Ordinary descriptions
        # such as 一栋三层 or 三层两室一厅 do not give a particular dwelling.
        if end > start.start() and (
            re.search(rf"单元|\d+{HOUSING_GAP}(?:号(?!楼)|室|房)|[东西南北中]户", text[start.end():end])
            or start[0].endswith("单元") and re.search(r"\d", text[start.end():end])
        ) and not LAYOUT_COUNT.match(text, end):
            yield start.start(), end
    for building in MASKED_BUILDING.finditer(text):
        unit = HOUSING_PARTS[1].match(text, building.end())
        if unit and MASKED_ROOM.match(text, unit.end()):
            yield unit.span()
    rooms = list(LIST_ROOM.finditer(text))
    for i, room in enumerate(rooms):
        if ((i and ROOM_JOIN.fullmatch(text, rooms[i-1].end(), room.start()))
                or (i + 1 < len(rooms) and ROOM_JOIN.fullmatch(text, room.end(), rooms[i+1].start()))):
            yield room.span()
    # With a shared final 室, a housing cue establishes what the bare values
    # represent. Do not reinterpret an arbitrary number list as addresses.
    for lead in ROOM_LIST_START.finditer(text):
        series = SHARED_ROOM_LIST.match(text, lead.end())
        if series:
            for value in SHARED_ROOM_NUMBER.finditer(text, series.start(), series.end()):
                stop = series.end() if text[value.end():series.end()].strip() == "室" else value.end()
                yield value.start(), stop


ADDRESS_DETAIL = re.compile(rf"(?:{ADDRESS_COMPONENT}[ \t]*)+(?:\d{{1,6}})?")
LABELED_CASE_NO = re.compile(
    rf"(?:\d{{4}}[ \t]*年?[ \t]*)?(?:(?:最高法|[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼兵军港澳台])(?:\d{{2,6}})?|[\u3400-\u9fff](?={_CASE_KIND}))"
    rf"{_CASE_KIND}[\u3400-\u9fff]{{0,5}}\d+号"
)
TAIL = re.compile(r"(?:尾号|后四位)(?:为|是|[：:]\s*)?\s*([0-9]{4})(?![0-9])")
ANSWER_ACCOUNT_QUESTION = re.compile(r"微信(?:号|账号)[ \t]*(?:是)?(?:什么|多少|哪个)[？?。]?$")
ANSWER_TAIL_QUESTION = re.compile(
    r"(?:银行[卡账帐]|付款卡|支付卡|借记卡|储蓄卡|信用卡|卡号)(?:号)?的?"
    r"(?:尾号|最后四位|后四位)[ \t]*(?:是)?(?:什么|多少|哪四位)[？?。]?$"
)
ANSWER_IDENTIFIER = re.compile(rf"\s*(?:(?:就是|是|为)[ \t]*)?[“\"「]?(?P<value>{HANDLE.pattern})[”\"」]?[。！.!]?\s*")
PARTY_DEFINITION = re.compile(r"^\s*(甲方|乙方)\s*(?:系|为)\s*([^，。；;\r\n]+)")
TURN = re.compile(r"^\s*(问话|答话|问|答)\s*[：:]")
PERSON_VALUE = re.compile(r"(?:[\u3400-\u9fff]{2,4}|[\u3400-\u9fff]{1,8}(?:[·・][\u3400-\u9fff]{1,8})+|[A-Za-z]+(?:[ .'-][A-Za-z]+)*)")
PERSON_NOTE = re.compile(r"代签|签字|不详|未签|本人|由.+|疑为|已更名")
VALUE_PATTERNS = {"mobile": PHONE_VALUE, "bank_account": FIELD_GROUP, "tail": FIELD_GROUP,
                  "id_card": FIELD_GROUP, "social": HANDLE}
VALUE_LENGTHS = {"mobile": (4, 15), "bank_account": (4, 22), "tail": (4, 4), "id_card": (8, 24)}
DEVICE_VALUE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_/:：-]*(?:[ \t　]+[A-Za-z0-9][A-Za-z0-9_/:：-]*)*")


def typical_name_form(value: str) -> bool:
    """For a token already matched by PERSON_VALUE, recognize ordinary name forms."""
    return (value.isascii() or "·" in value or "・" in value
            or has_surname(value) and (len(value) <= 3 or value.startswith(COMPOUND_SURNAMES)))


ORG_SUFFIX = re.compile(rf"(?:{_ORG_SUFFIX}|{ORG_END.pattern[:-1]}|{OFFICE_TYPE}|税务所|大队|支队|小学|中学)$")
ORG_TYPE = re.compile(
    rf"(?:医院|法院|人民法院|检察院|人民检察院|合议庭|(?:保险|物业|快递|物流|担保)?公司|"
    rf"(?:社区|当地|定点|公立|私立)医院|商业银行|银行|大学|学校|小学|中学|{ORG_SUFFIX.pattern[:-1]})"
)
REFERENCE_LEAD = re.compile(r"^(?:该(?:家|所|名)?|[这那](?:家|所|个|位)|[一各](?:家|所)|某(?:家|所)?|对方(?:的)?|本(?=院|校|公司))")
NAME_CLAUSE = re.compile(r"^(?:请[向给]|我(?:把|让|送|陪)|由)|让我|让他|让她|如果|所在的?|判决|是在|是由|的是")
ORG_TOKEN = re.compile(r"[\u3400-\u9fffA-Za-z0-9（）()·&]+")


def organization_value(value):
    """A complete typed value needs a name as well as an organizational ending."""
    suffix = ORG_SUFFIX.search(value)
    return (suffix is not None and suffix.start() > 0 and ORG_TOKEN.fullmatch(value) is not None
            and not ORG_TYPE.fullmatch(value) and not REFERENCE_LEAD.match(value)
            and not NAME_CLAUSE.search(value[:suffix.start()]))


def _scalar_field(text: str, start: int, end: int, label: str) -> Hit | None:
    raw = text[start:end]
    value = raw.strip(" \t\r\n　|｜")
    if value in EMPTY:
        return None
    start += raw.index(value)
    end = start + len(value)
    kind = FIELD_TYPES.get(label, "nickname")
    if kind == "keep":
        if label in REFERENCE_ID_FIELDS:
            boundary = DEVICE_VALUE.match(value)
        elif label in {"日期", "时间", "交易日期", "交易时间"}:
            boundary = re.match(DATE_TIME, value)
        elif label in {"方向", "借贷方向"}:
            boundary = re.match(r"借方?|贷方?|进账|入账|出账|收入|支出", value)
        else:
            boundary = AMOUNT_FIELD.match(value)
        if boundary is None:
            return None
        return Hit(start, start + len(boundary[0].rstrip()), kind, label, 110)
    if kind in {"party", "organization", "person"}:
        definition = re.search(r"[（(]\s*(?:以下)?简称", value)
        if definition:
            value = value[:definition.start()].rstrip()
            end = start + len(value)
    if kind == "nickname" and label in {"发言者", "通话方"} and (TITLE.fullmatch(value) or ROLE.fullmatch(value)):
        return Hit(start, end, "keep", label, 100)
    if kind == "party":
        kind = "organization" if organization_value(value) else "person"
    if kind == "person" and (ROLE.fullmatch(value) or len(value) == 1 or TITLE.fullmatch(value)):
        kind = "keep"
    if kind == "person" and (not PERSON_VALUE.fullmatch(value) or PERSON_NOTE.search(value)):
        return None
    # A role or account-holder column can contain an instruction or status.
    # The dedicated registration fields still provide independent name evidence.
    needs_context = (kind == "person" and (label not in {"姓名", "被询问人", "被讯问人"} or not typical_name_form(value))
                     or kind == "organization" and not organization_value(value))
    return Hit(start, end, kind, label, 100, needs_context=needs_context)


SIGNATURE_LABELS = {"签名", "签字", "签署人", "签名人", "签字人"}
SIGN_ACTION = r"(?:签字|签名|签署|签收|签章|签认|捺印|按手印|签)"
SIGN_PREDICATE = (rf"(?:已经|已|尚未|未能|未|没有|没)?(?:拒绝|拒不|不愿|不能|无法|不|拒|补|代|亲自)?"
                  rf"(?:在(?:本页|笔录|记录|文书)上)?{SIGN_ACTION}")
SIGN_ROLE = rf"(?:{ROLE.pattern}|当事人|代理人|家属|见证人)"
SIGN_STATUS = re.compile(rf"(?:(?:{SIGN_ROLE})\s*)?(?:{SIGN_PREDICATE}|(?:已阅|已核对|核对)(?:无误)?)")
SIGN_VERB_END = re.compile(rf"(?:{SIGN_PREDICATE}|在场|到场|见证)$")
SIGN_ACTOR = re.compile(rf"由?{SIGN_ROLE}?\s*(?P<name>{PERSON_VALUE.pattern})")
SIGN_LIST = re.compile(r"[^，,、；;。！？!?（）()\r\n]+")


def _signature_values(text, start, end, label):
    hits = []
    for piece in SIGN_LIST.finditer(text, start, end):
        value = piece[0].strip()
        if value in EMPTY:
            continue
        a = piece.start() + piece[0].index(value)
        b = a + len(value)
        if SIGN_STATUS.fullmatch(value) or re.fullmatch(SIGN_ROLE, value):
            hits.append(Hit(a, b, "keep", "签署情况", 112))
            continue
        if TITLE.fullmatch(value):
            continue
        # The verb owns its full inflection. With a greedy name, 张甲拒签
        # would be split into the name 张甲拒 and the single verb 签.
        verb = SIGN_VERB_END.search(value)
        if verb and not (verb.start() == 1 and verb[0] == "签"):
            who = SIGN_ACTOR.fullmatch(value[:verb.start()].rstrip())
            if who and not re.fullmatch(SIGN_ROLE, who["name"]) and not TITLE.fullmatch(who["name"]):
                lo, hi = who.span("name")
                hits.append(Hit(a + lo, a + hi, "signature", label, 0, b))
            hits.append(Hit(a + verb.start(), b, "keep", "签署动作", 112))
            continue
        if PERSON_VALUE.fullmatch(value):
            # A whole value identifies a slot where a registered name can recur.
            # Its length and the field label do not establish that it is a name.
            hits.append(Hit(a, b, "signature", label, 0))
    return hits


COURT_NO = re.compile(
    r"[（(〔【]\d{4}[）)〕】][ \t]*"
    r"(?:最高法|[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼兵军港澳台])[ \t]*(?:\d{2,6}[ \t]*)?"
    rf"{_CASE_KIND}[ \t]*(?:[\u3400-\u9fff]{{1,5}}[ \t]*)?\d+[ \t]*号"
)
CASE_VALUE = re.compile(rf"{COURT_NO.pattern}|{_CASE_NO.pattern}|{LABELED_CASE_NO.pattern}")
# A subordinate document or individual proceeding follows a recognized main number.
CASE_SUFFIX = re.compile(r"之[一二三四五六七八九十百零〇\d]+|（个\d+）|\(个\d+\)")
CASE_PROSE = re.compile(r"公告送达|送达|依据|根据|作出(?:的)?")
ARBITRATION_VALUE = re.compile(r"[一-鿿]{2,18}仲[一-鿿]{0,6}[（(〔【]\d{4}[）)〕】]第?\d+号")
EXTENSION = re.compile(r"(?:分机(?:号)?[：:为]?|转)[ \t]*([0-9]{1,6})(?!\d)")
INLINE_IDENTIFIER = re.compile(
    "(" + "|".join(sorted((label for label, kind in FIELD_TYPES.items()
                           if kind in VALUE_PATTERNS or kind == "case_number"), key=len, reverse=True))
    + rf")[ \t]*(?:为|是)[ \t]*(?=[+＋（(0-9A-Za-z*×]|{CASE_VALUE.pattern})"
)
CONTACT_END = re.compile(r"[。！？!?\r\n|｜]")
# Parentheses with digits alone can be an area code. Other parentheses are notes.
NOTE = re.compile(r"[（(]([^()（）]*)[）)]")
NUMBER_KINDS = {"id_card", "mobile", "bank_account", "tail", "number"}
MOVE_TO = r"(?:步行|开车|搬|迁|转|走|送)(?:到了?|至|往)"
ADDRESS_PUNCT = re.compile(rf"[（(）)，,、；;]|(?:后)?(?:{MOVE_TO}|改寄|另寄)")
# Parse from the start, in descending administrative order. A 小区 is a
# residential site, including when its name happens to end in the character 区.
AREA = re.compile(r"([\u3400-\u9fff]{1,14}?)(自治区|自治州|自治县|省|市|地区|盟|旗|县|园区|社区|小区|区|街道|乡|镇|村)")
LEVEL = {"省": 0, "自治区": 0, "市": 1, "自治州": 1, "地区": 1, "盟": 1,
         "区": 2, "自治县": 2, "县": 2, "旗": 2, "园区": 3, "街道": 3, "乡": 3, "镇": 3,
         "社区": 4, "小区": 4, "村": 4}

def administrative_parts(value):
    position, level = 0, -1
    while part := AREA.match(value, position):
        stem, suffix = part.groups()
        if LEVEL[suffix] <= level:
            break
        position, level = part.end(), LEVEL[suffix]
        yield stem, suffix, level, position


def _continues_area(first, second):
    first = re.sub(r"[、,， \t　]", "", first)
    previous = list(administrative_parts(first))
    if not previous or previous[-1][3] != len(first):
        return False
    following = next(administrative_parts(second), None)
    if following:
        return previous[-1][2] < following[2]
    return ADDRESS_CONTINUATION.match(second) or PREMISE.match(second) or ADDRESS_DETAIL.fullmatch(second)


ADDRESS_STATUS = re.compile(r"(?:(?:住址|地址|现址|去向|住所)(?:尚)?)?(?:不详|不明|未知|未提供|待核实)|无固定(?:住址|住所)|(?:已|已经)搬离")
ROUTED_ADDRESS = re.compile(r"(?:(?:另|改|转)(?:邮寄|寄|送达|送)(?:至|往|到)?|(?:邮寄|寄|送达|送)(?:至|往|到))\s*")
ROAD_VALUE = re.compile(rf"[\u3400-\u9fffA-Za-z0-9]+?(?:大道|街道|路|街|巷|弄)[ \t]*\d+(?:[-－]\d+)?(?:号楼|号|弄)(?:{ADDRESS_COMPONENT})*")


PREMISE_TYPE = r"(?:小区|社区|花园|公寓|大厦|广场|家园|新村|园区|苑)"
# A named site can end the address, or lead directly into building/unit/room.
PREMISE = re.compile(rf"([\u3400-\u9fffA-Za-z0-9]{{1,18}}?)({PREMISE_TYPE})")
BUILDING = re.compile(rf"{ADDRESS_COMPONENT}(?:[ \t]*{ADDRESS_COMPONENT})*")
NAMED_SITE = re.compile(r"[\u3400-\u9fffA-Za-z0-9]{1,16}?(?:交易市场|市场|大楼|停车场)")
SITE_DETAIL = re.compile(r"停车场|停车库|车库")
VILLAGE_NUMBER = re.compile(r"[\u3400-\u9fff]{0,7}\d+(?:[-－]\d+)?号(?!楼)")
ROOM_IN_PROSE = re.compile(r"(?<![0-9A-Za-z])\d{1,6}(?:室|房)(?!间)")
PLACE_JOIN = re.compile(r"的(?=(?:\d|[一二两三四五六七八九十])+(?:楼|层|栋|单元|室))")
PLACE_BREAK = re.compile(r"^(?:的|由|向|对|从|与|其|他们|我们|村里|家中|位于|曾在|用手|使用|人民政府)")
ROOM_AFTER_BUILDING = re.compile(r"\d{1,5}(?=$|[\s，,、。；;！？!?（）()])")
NAMED_BUILDING = re.compile(rf"[\u3400-\u9fff]{{1,12}}(?=[0-9A-Z]+(?:号楼|栋|幢|座|单元|室))")
ADDRESS_CLAUSE = (rf"另寄|改寄|搬离|{MOVE_TO}|"
                  r"已(?:经|搬|迁)|工作日|签收|收件|交付|交货|办理|登记|经营|收到|前往|随后|然后|转至")
ADDRESS_BREAK = re.compile(rf"[，,、。；;！？!?（）()\r\n]|{ADDRESS_CLAUSE}")


def delivery_end(text, start, limit):
    """Extend a door number only through adjoining delivery components."""
    boundary = ADDRESS_BREAK.search(text, start, limit)
    limit = boundary.start() if boundary else limit
    end = start
    while end < limit:
        at = end
        while at < limit and text[at] in " \t　":
            at += 1
        part = BUILDING.match(text, at, limit) or PREMISE.match(text, at, limit) or NAMED_BUILDING.match(text, at, limit)
        if not part and text.endswith(("号楼", "座", "栋", "幢", "单元", "层", "楼"), 0, end):
            part = ROOM_AFTER_BUILDING.match(text, at, limit)
        if not part:
            break
        end = part.end()
    return end


def address_end(text, start, limit, *, level=-1):
    """Assemble consecutive address components from a locally established start."""
    start_of_detail = start
    for stem, _, depth, end in administrative_parts(text[start:limit]):
        if depth <= level or PLACE_BREAK.match(stem) or re.search(r"的|由|向|其|曾在|搬到|走到", stem):
            break
        start_of_detail = start + end
        level = depth
    end = start_of_detail
    if not PLACE_BREAK.match(text[end:limit]):
        road = ROAD_VALUE.match(text, end, limit)
        site = PREMISE.match(text, end, limit) or NAMED_SITE.match(text, end, limit)
        door = VILLAGE_NUMBER.match(text, end, limit) if level == LEVEL["村"] else None
        component = road or site or door
        if component and not re.search(r"的|由|向|其", component[0]):
            end = component.end()
            if site is component:
                building = NAMED_SITE.match(text, end, limit)
                if building and building[0].endswith("大楼"):
                    end = building.end()
    join = PLACE_JOIN.match(text, end, limit) if end > start or level >= 0 else None
    detail = delivery_end(text, join.end() if join else end, limit)
    if not join or detail > join.end():
        end = detail
    site_detail = SITE_DETAIL.match(text, end, limit) if end > start_of_detail or start_of_detail > start else None
    return site_detail.end() if site_detail else end


def _address_parts(text, start, end):
    """Yield text and balanced annotations; only top-level punctuation separates items."""
    depth, pos, opened = 0, start, start
    for m in ADDRESS_PUNCT.finditer(text, start, end):
        if m[0] in "(（":
            if depth == 0:
                yield False, pos, m.start()
                opened = m.start()
            depth += 1
        elif m[0] in ")）" and depth:
            depth -= 1
            if depth == 0:
                yield True, opened, m.end()
                pos = m.end()
        elif depth == 0:
            yield False, pos, m.start()
            pos = m.end()
    yield False, (opened + 1 if depth else pos), end


def _address_values(text, start, end, label, *, inside_note=False):
    hits = []
    for annotation, a, b in _address_parts(text, start, end):
        if annotation:
            if (hits and hits[-1].kind == "address" and not text[hits[-1].end:a].strip()
                    and ADDRESS_DETAIL.fullmatch(text[a+1:b-1].strip())):
                hits[-1] = Hit(hits[-1].start, b, "address", label, 100)
            else:
                hits.extend(_address_values(text, a + 1, b - 1, label, inside_note=True))
            continue
        piece = text[a:b]
        value = piece.strip()
        lo = a + piece.index(value)
        hi = lo + len(value)
        if ADDRESS_STATUS.fullmatch(value):
            hits.append(Hit(lo, hi, "keep", "住址情况", 112))
            continue
        if value in EMPTY:
            continue
        if text[lo] in "从由" and ROAD_VALUE.match(text, lo + 1, hi):
            lo += 1
        route = ROUTED_ADDRESS.match(text, lo, hi)
        if route:
            lo = route.end()
        needs_context = False
        road = ROAD_VALUE.match(text, lo, hi)
        parsed = address_end(text, lo, hi) if next(administrative_parts(text[lo:hi]), None) else lo
        if road:
            hi = delivery_end(text, road.end(), hi)
        elif parsed > lo and (parsed == hi or not re.search(r"(?:省|市|县|区|镇|乡|村|街道)$", text[lo:parsed])):
            hi = parsed
        elif site := PREMISE.match(text, lo, hi):
            hi = delivery_end(text, site.end(), hi)
        elif not (ADDRESS_DETAIL.fullmatch(text[lo:hi]) or (not inside_note and a == start)
                  or route or ADDRESS_CONTINUATION.fullmatch(text[lo:hi])):
            continue
        else:
            stop = ADDRESS_BREAK.search(text, lo, hi)
            if stop:
                hi = stop.start()
            needs_context = not (ADDRESS_DETAIL.fullmatch(text[lo:hi]) or ADDRESS_CONTINUATION.fullmatch(text[lo:hi]))
        value_limit = b if road and hi < b else None
        if (hits and hits[-1].kind == "address" and not route and not inside_note
                and not text[hits[-1].end:lo].strip("，, \t　")
                and _continues_area(text[hits[-1].start:hits[-1].end], text[lo:hi])):
            hits[-1] = Hit(hits[-1].start, hi, "address", label, 100, value_limit)
        elif hi > lo:
            hits.append(Hit(lo, hi, "address", label, 100, value_limit, needs_context))
    return hits


def _number_parts(text, start, end, kind):
    """Split whitespace-separated complete identifiers, retain inseparable groupings."""
    value = text[start:end]
    if kind == "mobile":
        complete = r"1[3-9]\d{9}|0\d{9,11}"
    elif kind == "id_card":
        complete = r"\d{17}[0-9Xx]|\d{15}"
    elif kind == "bank_account":
        complete = r"\d{8,22}"
    else:
        complete = r"\d{4}"
    groups = list(re.finditer(r"[^\s]+", value))
    if len(groups) > 1 and all(re.fullmatch(complete, g[0]) for g in groups):
        return [(start + g.start(), start + g.end()) for g in groups]
    if kind == "mobile" and len(groups) > 1:
        # Independent domestic mobiles have an unambiguous 11-digit boundary,
        # including when only the second number is printed in groups.
        parts, offset = [], 0
        while offset < len(groups):
            first = groups[offset].start()
            for i in range(offset, len(groups)):
                last = groups[i].end()
                compact = re.sub(r"[\s-]", "", value[first:last])
                if len(compact) > 11:
                    return [(start, end)]
                if re.fullmatch(r"1[3-9]\d{9}", compact):
                    parts.append((start + first, start + last))
                    offset = i + 1
                    break
            else:
                return [(start, end)]
        return parts
    return [(start, end)]


def _identifier_values(text, start, end, kind, reason, priority, protected, *, minimum_length=None):
    pattern = CASE_VALUE if kind == "case_number" else VALUE_PATTERNS[kind]
    hits = []
    # Consume already understood spans before interpreting separators or number lengths.
    index = max(0, bisect_right(protected, start, key=lambda h: h.start) - 1)
    barriers = []
    limit = bisect_left(protected, end, key=lambda h: h.start)
    for h in protected[index:limit] if kind != "case_number" else ():
        if h.end > start:
            barriers.append((max(start, h.start), min(end, h.end)))
    for note in NOTE.finditer(text, start, end):
        # A labeled value can also be listed inside a note. Known dates and
        # amounts remain barriers there, exactly as in the rest of the field.
        if kind == "social":
            barriers.append(note.span())
    cursor = start
    for a, b in sorted(barriers) + [(end, end)]:
        for match in pattern.finditer(text, cursor, a):
            lo, hi = match.span()
            if RECORD_END.search(text, lo, hi):
                continue
            if kind not in VALUE_LENGTHS:
                if kind == "social":
                    prefix = text[start:lo].rstrip()
                    if prefix and not prefix.endswith(("为", "是", "、", "，", ",", "；", ";", "/", "／", "和", "与", "及")):
                        continue
                hits.append(Hit(lo, hi, kind, reason, priority))
                continue
            if lo > start and text[lo - 1].isascii() and text[lo - 1].isalnum():
                continue
            # In prose following a value, a count/year is not another account
            # merely because it falls inside the field's outer sentence.
            if re.match(r"(?:年|月|日|时|分(?!机)|秒|人|次|个|件|份|笔|页|台|元|万|%)", text[hi:end]):
                continue
            for x, y in _number_parts(text, lo, hi, kind):
                n = sum(ch.isdigit() or ch in "xX*×" for ch in text[x:y])
                low, high = VALUE_LENGTHS[kind]
                if kind == "mobile" and text.startswith("00", x):
                    high += 2
                if kind == "mobile" and n < 7 and not (
                        x == start or not text[start:x].strip() or text[start:x].rstrip()[-1:] in "、，,；;/／为是"
                        or EXTENSION.search(text, max(start, x-6), y) or any(token in text[x:y] for token in "*×Xx")):
                    continue
                if n < (minimum_length or low):
                    continue
                if n > high and minimum_length:
                    continue
                tag = "number" if n > high else kind
                hits.append(Hit(x, y, tag, reason, priority))
        cursor = max(cursor, b)
    if kind == "mobile":
        for ext in EXTENSION.finditer(text, start, end):
            hits.append(Hit(*ext.span(1), "mobile", "分机", priority + 1))
    return sorted(set(hits), key=lambda h: (h.start, -h.priority, -h.end))


CSV_ROOM_CODE = re.compile(
    r"(?:[一-鿿A-Za-z0-9]{0,20}(?:小区|花苑|花园|社区|家园|公寓|大厦|园|苑|区|期)[ \t]*)?"
    r"\d{1,4}(?:[ \t]*[-－—#＃][ \t]*\d{1,4}){1,2}(?:室|房)?"
)


def _field_values(text, start, end, label, protected, *, csv_room=False, stage=QwenRules.LEGACY):
    kind = FIELD_TYPES[label]
    if label in SIGNATURE_LABELS:
        return _signature_values(text, start, end, label)
    if kind in VALUE_PATTERNS or kind == "case_number":
        return _identifier_values(text, start, end, kind, label, 110, protected)
    if kind == "address":
        if label == "房号":
            value = text[start:end].strip()
            a = start + len(text[start:end]) - len(text[start:end].lstrip())
            hits = []
            for atom in VALUE_LIST.finditer(value):
                part = atom[0].strip()
                pos = a + atom.start() + len(atom[0]) - len(atom[0].lstrip())
                if stage >= QwenRules.ROOM_LABEL_CONTEXT and BARE_LABELED_ROOM.fullmatch(part):
                    # The label alone supplies no location. An independently
                    # confirmed residence can still win at a higher priority.
                    hits.append(Hit(pos, pos + len(part), "keep", "仅有房号标签", 61))
                    continue
                stop = len(part) if csv_room and CSV_ROOM_CODE.fullmatch(part) else _property_end(part)
                if stop:
                    hits.append(Hit(pos, pos + stop, kind, label, 102))
            return hits
        return _address_values(text, start, end, label)
    hit = _scalar_field(text, start, end, label)
    return [hit] if hit else []


def answer_identifier_hits(text, answers, protected=()):
    """Read a standalone value using the identifier requested by its paired question."""
    for question, answer in answers:
        query = text[slice(*question)].strip()
        if ANSWER_ACCOUNT_QUESTION.search(query):
            kind, reason = "social", "问答中的微信号"
        elif ANSWER_TAIL_QUESTION.search(query):
            kind, reason = "tail", "问答中的银行卡尾号"
        else:
            continue
        reply = ANSWER_IDENTIFIER.fullmatch(text, *answer)
        if reply is None or kind == "tail" and re.fullmatch(r"[0-9]{4}", reply["value"]) is None:
            continue
        a, b = reply.span("value")
        yield from _identifier_values(text, a, b, kind, reason, 110, protected)


def _label_value_end(line, start, limit, label):
    kind = FIELD_TYPES[label]
    if kind in IDENTIFIER_FIELDS or label in SIGNATURE_LABELS:
        boundary = CONTACT_END.search(line, start, limit)
    elif kind == "address":
        boundary = FIELD_END.search(line, start, limit)
    else:
        separators = r"[，。；;|｜\t]" if kind == "keep" else r"[，,。；;|｜\t]"
        boundary = re.compile(separators).search(line, start, limit)
    return boundary.start() if boundary else limit


def _separator(line: str) -> str | None:
    if "\t" in line:
        return "\t"
    if "|" in line:
        return "|"
    if "," in line:
        return ","
    return "  " if "  " in line.strip() else None


def _csv_record(text: str, start: int) -> tuple[list[tuple[int, int]], int] | None:
    cells = []
    cursor = start
    while True:
        match = CSV_CELL.match(text, cursor)
        if match is None:
            return None
        a, b = match.span(1)
        cells.append((a + 1, b - 1) if text.startswith('"', a) else (a, b))
        if not text.startswith(",", b):
            return cells, b
        cursor = b + 1


def _csv_bounds(text, layout):
    offset = 0
    while offset < len(text):
        record = _csv_record(text, offset)
        if record is None:
            raise ValueError(f"CSV 第 {offset} 字符后的记录引号不完整。")
        cells, end = record
        following = RECORD_END.match(text, end)
        offset, start = (following.end() if following else end), offset
        layout.add_csv_record(text, start, offset, cells)


def _cells(line: str, offset: int, delim: str | None) -> list[tuple[int, int]]:
    if delim is None:
        return []
    if delim == ",":
        record = _csv_record(line, 0)
        return [(offset + a, offset + b) for a, b in record[0]] if record else []
    if delim == "  ":
        return [(offset + m.start(), offset + m.end()) for m in ALIGNED_CELL.finditer(line)]
    cells = [(offset + m.start(), offset + m.end()) for m in re.finditer(f"[^{re.escape(delim)}]*", line)
             if m.start() == 0 or line[m.start()-1] == delim]
    if delim == "|" and line.lstrip().startswith("|") and cells:
        cells.pop(0)
    if delim == "|" and line.rstrip().endswith("|") and cells:
        cells.pop()
    return cells


HEADER_NAMES = set(FIELD_TYPES) | {"摘要", "备注", "序号", "用途", "币种", "开户行", "交易类型", "渠道", "交易摘要"}
IDENTIFIER_FIELDS = set(VALUE_PATTERNS) | {"case_number"}
INTERVIEWEE = re.compile(r"^\s*(?:被询问人|被讯问人)\s*[：:]")
AMOUNT_CAPTION = re.compile(r"(?:金额|总额|余额)(?:\s*[（(](?:人民币|万)?元[）)])?$")
ALIGNED_CELL = re.compile(r"[^ \t\r\n\f]+(?: [^ \t\r\n\f]+)*")
PARTY_CAPTIONS = {"债权人": "债权人名称", "债权人姓名或名称": "债权人名称",
                  "债权人姓名": "姓名", "职工姓名": "姓名"}
AMOUNT_COLUMNS = {"本金", "利息", "罚息", "工资", "医疗费", "伤残补助", "养老金垫付",
                  "医保金垫付", "公积金", "补偿金", "职工债权（合计）", "普通债权（赔偿金）", "普通债权（劣后）"}
TOTAL_CELL = re.compile(r"(?:小计|合计|总计)")
SEQUENCE_CAPTIONS = {"序号", "债权编号", "债权人编号"}


def _column_label(value):
    caption = "".join(value.split())
    if AMOUNT_CAPTION.search(caption) or caption in AMOUNT_COLUMNS:
        return "金额"
    if caption in SEQUENCE_CAPTIONS:
        return caption
    if caption.endswith(("房号", "房屋坐落", "（房号）", "(房号)")) or caption == "房屋信息":
        return "房号"
    if caption.endswith("姓名"):
        return "姓名"
    if caption in {"法院", "受理法院"}:
        return "单位名称"
    return PARTY_CAPTIONS.get(caption, value)


def _header(values, columns, cells, text):
    if sum(v in FIELD_TYPES or v in SEQUENCE_CAPTIONS for v in values) < 2 or any(re.search(r"\d(?:[ \t.-]*\d){2}", v) for v in values):
        return False
    if len(cells) != len(values):
        return False
    if values[0] in SEQUENCE_CAPTIONS and text[slice(*cells[0])].strip().isdigit():
        return True
    if all(v in HEADER_NAMES or v in columns for v in values):
        return True
    # A typed value in the following record supports a header with custom captions.
    for label, (a, b) in zip(values, cells):
        value = text[a:b].strip()
        kind = FIELD_TYPES.get(label)
        if kind in {"id_card", "bank_account", "mobile"} and re.search(r"\d{4}", value):
            return True
        if kind == "keep" and re.fullmatch(DATE_TIME, value):
            return True
        if label == "金额" and AMOUNT_FIELD.fullmatch(value):
            return True
    return False


HAN_TOKEN = re.compile(r"[\u3400-\u9fff]{2,4}")
TABLE_OFFICE = re.compile(r"(?:财政局|(?:国资|市场)监管局|税务(?:总局|分局|局)|管理局|分局|办事处|"
                          r"(?:合伙企业|管理中心)[（(](?:有限|普通)合伙[）)])$")
ENGLISH_ORG = re.compile(r"\b(?:bank|company|group|university|corporation)\b.*\b(?:branch|limited|ltd|inc|llc)\.?$",
                         re.IGNORECASE)
PROPERTY_UNIT = re.compile(
    rf"(?:[一-鿿]{{1,8}}[ \t]*(?=\d))?(?:{ADDRESS_COMPONENT}|负[一二三四五六七八九十\d]+层)"
    rf"(?:[ \t]*(?:{ADDRESS_COMPONENT}|负[一二三四五六七八九十\d]+层))*"
    r"(?:[ \t]*\d{1,6})?"
)
PROPERTY_DETAIL = re.compile(
    r"(?:宿舍)?(?:由[东南西北]向[东南西北])?第[ \t]*[一二三四五六七八九十百\d]+"
    r"(?:[ \t]*间(?:及前方)?|个(?:车位|柱子)|至第[一二三四五六七八九十百\d]+个柱子之间)"
)
VALUE_LIST = re.compile(r"[^、，,；;]+")


def _registered_name(value):
    return (PERSON_VALUE.fullmatch(value) and typical_name_form(value)
            and not (ROLE.fullmatch(value) or TITLE.fullmatch(value) or PERSON_NOTE.search(value)))


def _table_party_kind(value, name_only=False):
    if ORG_TYPE.fullmatch(value) or REFERENCE_LEAD.match(value):
        return None
    if _registered_name(value) and (name_only or not value.isascii()):
        return "person"
    office = TABLE_OFFICE.search(value)
    if not name_only and (organization_value(value) or ENGLISH_ORG.search(value)
                          or office and office.start() > 0 and ORG_TOKEN.fullmatch(value)
                          and not NAME_CLAUSE.search(value[:office.start()])):
        return "organization"
    if _registered_name(value):
        return "person"
    return None


PROPERTY_FLOOR = re.compile(r"(?:地下室栋)?(?:-?\d+(?:栋|幢|楼|层|单元))*-?\d+(?:号|室|房)")
PROPERTY_SITE = re.compile(r"[一-鿿]{1,10}(?:花园|小区|大厦)(?=\d)")
ROOM_CODE = re.compile(
    r"(?:公寓|商铺|车库|车位|住宅|宿舍|[A-Za-z](?:栋|座|区))?"
    r"\d{1,6}(?:[-－]\d{1,5})*(?=[ \t]*(?:$|[（(]|等[一二两三四五六七八九十\d]+[间套户个]))"
)
SCHEDULE_ROOM = re.compile(r"(?:本院)?第[零〇一二三四五六七八九十百\d]+法庭")


def _property_end(value):
    if PROPERTY_CODE.fullmatch(value):
        return len(value)
    # Within a room-number column, an address may end with a basement,
    # a signed floor number, or another named building within the same site.
    end = address_end(value, 0, len(value))
    prefix = PROPERTY_UNIT.match(value)
    cut = max(end, prefix.end() if prefix else 0)
    if cut:
        site = PROPERTY_SITE.match(value, cut)
        rest = site.end() if site else cut
        floor = PROPERTY_FLOOR.match(value, rest)
        if floor:
            cut = floor.end()
    code = ROOM_CODE.match(value)
    detail = PROPERTY_DETAIL.match(value, prefix.end()) if prefix else None
    return max(cut, housing_end(value, 0), code.end() if code else 0, detail.end() if detail else 0)


def _table_parties(text, start, end, *, name_only):
    value = text[start:end].strip()
    a = start + len(text[start:end]) - len(text[start:end].lstrip())
    kind = _table_party_kind(value, name_only)
    if kind:
        yield Hit(a, a + len(value), kind, "表格主体", 102)
        return
    for atom in VALUE_LIST.finditer(text, a, end):
        value = atom[0].strip()
        if value and (kind := _table_party_kind(value, name_only)):
            start = atom.start() + len(atom[0]) - len(atom[0].lstrip())
            yield Hit(start, start + len(value), kind, "表格主体", 102)


INLINE_CREDIT = re.compile(r"(?:统一社会信用代码|纳税人识别号|社会信用代码)[ \t　]*([A-Za-z0-9]{18})(?![A-Za-z0-9])")
CREDIT_FIELD_LABELS = CREDIT_LABELS | {"税号", "开票税号"}
EXPLICIT_CREDIT = re.compile(
    rf"(?<![A-Za-z0-9_])(?:{'|'.join(sorted(CREDIT_FIELD_LABELS, key=len, reverse=True))})"
    rf"{HORIZONTAL}*(?:[：:]|为|是){HORIZONTAL}*(?P<code>[A-Za-z0-9]{{18}})(?![A-Za-z0-9_*-])"
)
INVOICE_CREDIT = re.compile(
    rf"(?m)^{HORIZONTAL}*(?:(?:甲方|乙方|购方|销方){HORIZONTAL}*)?(?:开票|发票)(?:信息|资料)"
    rf"{HORIZONTAL}*[：:][^\r\n\f]*(?:\r\n|\r|\n){HORIZONTAL}*(?P<code>[A-Za-z0-9]{{18}})"
    rf"{HORIZONTAL}*(?=[\r\n\f]|$)"
)
SPACED_ACCOUNT = re.compile(
    rf"(?m)(?:^|[。；;，,]){HORIZONTAL}*(?:(?:银行|收款|开户|对公){HORIZONTAL}*)?"
    rf"(?P<label>[账帐]){HORIZONTAL}+(?:号|户){HORIZONTAL}*[：:]{HORIZONTAL}*"
)
EXPLICIT_CONTACT = re.compile(
    rf"(?:^|[\r\n\f。；;，,：:]){HORIZONTAL}*(?:"
    rf"(?:传真(?:号码|号)?|(?:(?:联系|办公|固定){HORIZONTAL}*)?电{HORIZONTAL}+话)"
    rf"{HORIZONTAL}*[：:]|(?:意见反馈方式|联系方式){HORIZONTAL}*[：:]{HORIZONTAL}*电话)"
    rf"{HORIZONTAL}*"
)
CONTACT_ATOM = re.compile(
    rf"(?:1[3-9][0-9]{{9}}|(?:0[0-9]{{2,3}}|[（(]0[0-9]{{2,3}}[）)])"
    rf"{HORIZONTAL}*(?:[-－—]{HORIZONTAL}*)?[0-9]{{7,8}}|[0-9]{{7,8}})"
    r"(?![A-Za-z0-9_*＊×-]|\.[A-Za-z0-9]|年|月|日|元|万|页|次|件|份|%)"
)
CONTACT_LIST_SEPARATOR = re.compile(rf"{HORIZONTAL}*[、/／]{HORIZONTAL}*")
CONTACT_COLUMN = {"承办人联系方式", "承办人联系电话", "承办人及联系方式", "联系人及联系方式", "传真", "传真号码"}
CONTACT_WITH_NAME = {"承办人及联系方式", "联系人及联系方式"}
CONTACT_NAME_LINE = re.compile(rf"{HORIZONTAL}*[一-鿿]{{2,8}}{HORIZONTAL}*(?:\r\n|\r|\n){HORIZONTAL}*")
CONTACT_CELL = re.compile(rf"{HORIZONTAL}*(?P<number>{CONTACT_ATOM.pattern}){HORIZONTAL}*")
SHORT_PLATE = r"[A-Z]{3}[0-9]{3}(?![A-Z0-9_*＊×-])"
SHORT_PLATE_FIELD = re.compile(
    rf"(?:^|[\r\n。；;，,]){HORIZONTAL}*(?:车牌号(?:码)?|车牌|号牌(?:号码)?|车辆号牌)"
    rf"{HORIZONTAL}*[：:]{HORIZONTAL}*(?P<plate>{SHORT_PLATE})"
)
SHORT_PLATE_DRIVING = re.compile(
    rf"驾驶{HORIZONTAL}*(?P<plate>{SHORT_PLATE})"
    rf"(?={HORIZONTAL}*(?:号牌|机动车|(?:小型|大型)(?:客车|汽车|轿车|货车)))"
)
BUILDING_ID = re.compile(r"(?:[A-Za-z]|[0-9]{1,4})(?:号楼|号栋|号幢|栋|幢|座|#)?")
PARKING_ID = re.compile(r"(?=[A-Za-z0-9#-]*\d)[A-Za-z0-9]+(?:[#-][A-Za-z0-9]+)*(?:号)?")
PROPERTY_COLUMNS = {**dict.fromkeys(("楼栋", "楼栋号", "楼号", "幢号"), BUILDING_ID),
                    **dict.fromkeys(("车位", "车位号", "车库号"), PARKING_ID)}


def _labeled_credit(text, a, b, reason):
    if _USCC.fullmatch(text[a:b].upper()):
        return Hit(a, b, "uscc", reason, 112)
    return None


def _explicit_identifier_hits(text, plate_text, protected, *, stage):
    for label in SPACED_ACCOUNT.finditer(text):
        if label["label"] == "帐" and stage < QwenRules.EXPLICIT_CONTACTS:
            continue
        number = NUMBER_GROUP.match(text, label.end())
        if number and not re.match(r"[A-Za-z0-9_*＊×]|年|月|日|元|万|%", text[number.end():number.end()+1]):
            yield from _identifier_values(text, *number.span(), "bank_account", "空格分隔的账号字段",
                                          105, protected, minimum_length=8)
    for match in EXPLICIT_CREDIT.finditer(text):
        if hit := _labeled_credit(text, *match.span("code"), "明确标注的信用代码"):
            yield hit
    for match in INVOICE_CREDIT.finditer(text):
        code = match["code"].upper()
        if _USCC.fullmatch(code) and _uscc_checksum_ok(code):
            yield Hit(*match.span("code"), "uscc", "开票信息下的信用代码", 112)
    for pattern in (SHORT_PLATE_FIELD, SHORT_PLATE_DRIVING):
        for match in pattern.finditer(plate_text):
            yield Hit(*match.span("plate"), "plate", "车牌号", 92)


def _explicit_contact_values(text, start, end, reason, protected):
    # Consume a list only while the field contains complete single-line values.
    while number := CONTACT_ATOM.match(text, start, end):
        for hit in _identifier_values(text, *number.span(), "mobile", reason, 110, protected, minimum_length=7):
            if (hit.start, hit.end) == number.span():
                yield hit
        separator = CONTACT_LIST_SEPARATOR.match(text, number.end(), end)
        if not separator:
            break
        start = separator.end()


def _contact_column_hits(text, layout, protected):
    if not layout.csv_rows:
        return
    header, _ = _csv_record(text, layout.csv_rows[0][0])
    columns = [(i, value) for i, span in enumerate(header)
               if (value := text[slice(*span)].strip()) in CONTACT_COLUMN]
    if not columns:
        return
    for start, _ in layout.csv_rows[1:]:
        cells, _ = _csv_record(text, start)
        if len(cells) != len(header):
            continue
        for i, label in columns:
            a, b = cells[i]
            if label in CONTACT_WITH_NAME and (name := CONTACT_NAME_LINE.match(text, a, b)):
                a = name.end()
            if value := CONTACT_CELL.fullmatch(text, a, b):
                yield from _explicit_contact_values(text, *value.span("number"), label, protected)


def court_single_space_signatures(text):
    """Find single-space signature lines in a footer marked by a ruling or date."""
    singles = {}
    previous = ""
    signature_block = False
    after_signature_date = False
    for source in re.finditer(r"[^\r\n]+", text):
        line = source[0]
        if "\f" not in line and not line.strip():
            continue
        single = SINGLE_SPACE_SIGNATURE.fullmatch(line)
        if (single and typical_name_form(single[3]) and not TITLE.fullmatch(single[3])
                and not ROLE.fullmatch(single[3]) and not SIGNATURE_TITLE_END.search(single[3])):
            singles[source.start()] = single
            signature_block = True
            continue
        if COURT_SIGNATURE.fullmatch(line):
            signature_block = True
            continue
        signing_date = bool(signature_block and COURT_SIGNING_DATE.fullmatch(line.strip()))
        if after_signature_date or COURT_DECISION_END.fullmatch(previous) or signing_date:
            yield from singles.items()
        singles.clear()
        previous = line.strip()
        after_signature_date = signing_date
        signature_block = False
    if after_signature_date or COURT_DECISION_END.fullmatch(previous):
        yield from singles.items()


def read_fields(text: str, *, stage=QwenRules.LEGACY, csv_input=False) -> Layout:
    """Read structure once; all ranges refer to the unmodified source."""
    text = text.translate(WIDTH)
    layout = Layout()
    single_signatures = (dict(court_single_space_signatures(text))
                         if stage >= QwenRules.SINGLE_SPACE_SIGNATURES and not csv_input else {})
    if csv_input:
        _csv_bounds(text, layout)
    hits, free = layout.hits, layout.free
    protected = [Hit(m.start(), m.end(), "keep", "日期、时间或金额", 108) for m in DATE_AMOUNT.finditer(text)]
    protected.extend(Hit(*m.span("amount"), "keep", "中文金额", 108)
                     for m in HAN_AMOUNT.finditer(text)
                     if PAYMENT_CONTEXT.search(text[max(0, m.start()-24):m.start()]))
    protected.extend(Hit(*m.span(), "email", "邮箱", 109) for m in _EMAIL.finditer(text))
    protected.sort(key=lambda h: h.start)
    pending_label = None
    question = answer = None
    columns: list[str] = []
    separator = None
    after_blank = False
    chat = False
    court_roles = set()
    last_court_question = ""
    prose_continues = False
    offset = 0
    while offset < len(text):
        previous_prose, prose_continues = prose_continues, False
        if text[offset] == "\f":
            columns = []
            pending_label = None
            if question and answer:
                layout.answers.append((question, answer))
            question = answer = None
            layout.sections.append(offset)
            offset += 1
            continue
        newline = RECORD_END.search(text, offset)
        end = newline.start() if newline else len(text)
        following = newline.end() if newline and newline[0] != "\f" else end
        line = text[offset:end]
        delim = separator if columns else _separator(line)
        csv_record = _csv_record(text, offset) if csv_input or columns and delim == "," else None
        if csv_record and (csv_input or len(csv_record[0]) == len(columns)):
            cells, end = csv_record
            newline = RECORD_END.match(text, end)
            following = newline.end() if newline and newline[0] != "\f" else end
            line = text[offset:end]
            if csv_input:
                delim = ","
        else:
            cells = _cells(line, offset, delim)
        values = [text[a:b].strip() for a, b in cells]

        def header_at(candidate_values, delimiter):
            labels = [_column_label(value) for value in candidate_values]
            if csv_input:
                labels = ["房号" if label in {"房屋坐落位置", "房屋座落位置"} else label for label in labels]
            if delimiter == "  " and labels and labels[0] in SEQUENCE_CAPTIONS:
                labels = ["债权人名称" if label in {"名称", "主体名称"} else label for label in labels]
            if sum(v in FIELD_TYPES or v in SEQUENCE_CAPTIONS for v in labels) < 2:
                return None
            blank = re.compile(r"(?:[ \t]*(?:\r\n|\r|\n))*").match(text, following)
            data_start = blank.end()
            record = _csv_record(text, data_start) if delimiter == "," else None
            if record:
                following_cells = record[0]
            else:
                next_break = RECORD_END.search(text, data_start)
                next_end = next_break.start() if next_break else len(text)
                following_cells = _cells(text[data_start:next_end], data_start, delimiter)
            if _header(labels, columns, following_cells, text):
                return labels
            return None

        if columns and (after_blank or len(cells) != len(columns)):
            candidate_separator = _separator(line)
            if candidate_separator and candidate_separator != delim:
                candidate_cells = _cells(line, offset, candidate_separator)
                candidate_values = [text[a:b].strip() for a, b in candidate_cells]
                if header_at(candidate_values, candidate_separator):
                    delim, cells, values = candidate_separator, candidate_cells, candidate_values
        if not line.strip():
            after_blank = True
            pending_label = None
            offset = following
            continue
        new_header = header_at(values, delim)
        numbered_table = any(label in SEQUENCE_CAPTIONS for label in columns)
        totals = numbered_table and values and TOTAL_CELL.fullmatch("".join(values[0].split()))
        if totals and not all(v in EMPTY or AMOUNT_FIELD.fullmatch(v) for v in values[1:]):
            totals = None
        in_table = new_header or totals or bool(columns and len(cells) == len(columns))
        credit_pair = stage >= QwenRules.IDENTIFIERS and delim == "," and len(cells) == 2 and values[0] in CREDIT_LABELS
        if stage >= QwenRules.CSV and not csv_input and delim == "," and (in_table or credit_pair):
            layout.add_csv_record(text, offset, following, cells)
        if stage >= QwenRules.EXPLICIT_IDENTIFIERS and delim == "," and not new_header:
            for index, label in enumerate(values[:-1]):
                if label not in CREDIT_FIELD_LABELS or not values[index + 1]:
                    continue
                a, b = cells[index + 1]
                a += len(text[a:b]) - len(text[a:b].lstrip())
                if hit := _labeled_credit(text, a, a + len(values[index + 1]), "相邻表格字段中的信用代码"):
                    hits.append(hit)
        heading = HEADING.match(line) or CHAT_HEADING.match(line)
        turn = TURN.match(line) if not in_table else None
        if heading or INTERVIEWEE.match(line) or turn:
            chat = bool(CHAT_HEADING.match(line))
        court = None if in_table or turn else COURT_TURN.match(line)
        speaker = None if in_table or turn else court or CHAT.match(line)
        if not speaker and chat and not heading:
            bare = BARE_CHAT.match(line)
            if bare and (bare[1] not in FIELD_TYPES or ROLE.fullmatch(bare[1])):
                speaker = bare
        message_start = offset + speaker.end() if speaker else offset
        if speaker:
            layout.speakers[message_start] = offset + speaker.start(1), offset + speaker.end(1)
        if heading or INTERVIEWEE.match(line) or new_header or (columns and not in_table):
            layout.sections.append(offset)

        asks = turn and turn[1].startswith("问")
        if in_table or heading or speaker or INTERVIEWEE.match(line) or asks:
            if question and answer:
                layout.answers.append((question, answer))
            question = answer = None
        if asks:
            question = (offset + turn.end(), end)
        elif question and (turn or answer):
            answer = (answer[0] if answer else offset + turn.end(), end)

        continuation = pending_label
        pending_label = None
        after_blank = False
        if new_header:
            columns = new_header
            separator = delim
            hits.append(Hit(offset, following, "keep", "表头", 115))
        elif credit_pair:
            a, b = cells[1]
            code = re.sub(r"[ \t]", "", values[1]).upper()
            if _USCC.fullmatch(code):
                a += len(text[a:b]) - len(text[a:b].lstrip())
                hits.append(Hit(a, a + len(values[1]), "uscc", "统一社会信用代码", 112))
        elif totals:
            hits.append(Hit(offset, end, "keep", "表内汇总", 114))
            if totals[0] != "小计":
                columns = []
        elif columns and len(cells) == len(columns):
            for label, (a, b), value in zip(columns, cells, values):
                if not value or re.fullmatch(r"[:\- ]+", value):
                    continue
                if label == "法庭" and SCHEDULE_ROOM.fullmatch(value):
                    hits.append(Hit(a, b, "keep", "庭期表庭号", 112))
                    continue
                property_id = PROPERTY_COLUMNS.get(label)
                if property_id and property_id.fullmatch(value):
                    start = a + len(text[a:b]) - len(text[a:b].lstrip())
                    hits.append(Hit(start, start + len(value), "address", "独立列内的楼栋或车位编号", 102))
                    continue
                if numbered_table and label in {"债权人名称", "姓名"}:
                    values_in_cell = list(_table_parties(text, a, b, name_only=label == "姓名"))
                else:
                    values_in_cell = (_field_values(text, a, b, label, protected, csv_room=csv_input, stage=stage)
                                      if label in FIELD_TYPES else [])
                if values_in_cell:
                    hits.extend(values_in_cell)
                    if label in SIGNATURE_LABELS or any(hit.value_limit is not None or hit.needs_context for hit in values_in_cell):
                        free.append(Passage(a, b, f"{label}："))
                        continue
                    cursor = a
                    for value_hit in values_in_cell:
                        if text[cursor:value_hit.start].strip():
                            free.append(Passage(cursor, value_hit.start, f"{label}："))
                        cursor = value_hit.end
                    if text[cursor:b].strip():
                        free.append(Passage(cursor, b, f"{label}："))
                elif value not in EMPTY:
                    free.append(Passage(a, b, f"{label}：" if label else ""))
        else:
            columns = []
            body_start = message_start - offset
            fields = sorted((*LABEL.finditer(line, body_start), *INLINE_IDENTIFIER.finditer(line, body_start)),
                            key=lambda m: m.start())
            context = text[slice(*question)] if question and answer else ""
            if continuation and not (speaker or turn or heading):
                first = len(line) - len(line.lstrip())
                limit = fields[0].start() if fields else len(line)
                limit = _label_value_end(line, first, limit, continuation)
                kind = FIELD_TYPES[continuation]
                pattern = CASE_VALUE if kind == "case_number" else VALUE_PATTERNS.get(kind)
                if first < limit and (pattern is None or pattern.match(line, first, limit)):
                    hits.extend(_field_values(text, offset + first, offset + limit, continuation, protected, stage=stage))
                    context = context or f"{continuation}："
            party = PARTY_DEFINITION.match(line) if not speaker else None
            if party:
                hit = _scalar_field(text, offset + party.start(2), offset + party.end(2), party[1])
                if hit:
                    hits.append(hit)
            if speaker:
                a, b = layout.speakers[message_start]
                role = COURT_ROLE_PREFIX.match(text[a:b]) if court and not chat else None
                if role:
                    court_roles.add(role[0])
                    hits.append(Hit(a, a + role.end(), "keep", "庭审角色", 112))
                    a += role.end()
                    if text[a:b].strip():
                        hit = _scalar_field(text, a, b, "姓名")
                        if hit:
                            hits.append(hit)
                    utterance = text[message_start:end]
                    if "自然情况" in utterance and re.search(r"[？?]", utterance):
                        last_court_question = utterance
                    elif last_court_question:
                        layout.court_replies.append(Passage(message_start, end, last_court_question))
                        last_court_question = ""
                else:
                    value = text[a:b]
                    if court and not chat:
                        hit = (_scalar_field(text, a, b, "姓名")
                               if court_roles and HAN_TOKEN.fullmatch(value) and typical_name_form(value) else None)
                    else:
                        hit = _scalar_field(text, a, b, "发言者")
                    if hit:
                        hits.append(hit)
            signature = COURT_SIGNATURE.fullmatch(line) if not speaker and not fields else None
            signed = signature or (single_signatures.get(offset) if not speaker and not fields else None)
            if signed:
                name = "".join(signed[3].split())
                if HAN_TOKEN.fullmatch(name) and typical_name_form(name):
                    hits.append(Hit(offset + signed.start(3), offset + signed.end(3), "person", "裁判署名", 102))
                    hits.append(Hit(offset + signed.start(2), offset + signed.end(2),
                                    "keep", "裁判署名职务", 112))
            for i, field in enumerate(fields):
                if i + 1 == len(fields):
                    limit = len(line)
                    if not line[field.end():].strip():
                        pending_label = field[1]
                else:
                    limit = fields[i + 1].start()
                end_of_value = _label_value_end(line, field.end(), limit, field[1])
                hits.extend(_field_values(text, offset + field.end(), offset + end_of_value, field[1], protected, stage=stage))
            if line.strip():
                if (layout.court_replies and layout.court_replies[-1].start == message_start):
                    context = layout.court_replies[-1].context
                prose = not (speaker or turn or fields or heading or signature or continuation)
                if (answer and free and answer[0] < free[-1].end) or (prose and previous_prose):
                    previous = free[-1]
                    free[-1] = Passage(previous.start, end, previous.context)
                else:
                    free.append(Passage(offset if court and not chat else message_start, end, context[-96:]))
                prose_continues = prose and not line.rstrip().endswith(("。", "！", "？", ".", "!", "?", "；", ";"))
        offset = following
    if question and answer:
        layout.answers.append((question, answer))

    for passage in free:
        value = passage.value(text)
        for m in COURT_NO.finditer(value):
            if re.search(r"[ \t]", m[0]):
                hits.append(passage.project(*m.span(), "case_number", "法院案号", 106))
    if court_roles:
        roles = re.compile("|".join(sorted(court_roles, key=len, reverse=True)))
        for passage in free:
            value = passage.value(text)
            for m in roles.finditer(value):
                # Vocatives and procedural subjects use the same roles as the headings.
                if (not value[:m.start()].strip() or re.search(r"(?:请|向|由|申请|通知|要求|询问)[ \t]*$", value[:m.start()])
                        or re.match(r"[，：,:]|到庭|出庭|说明|询问|回答", value[m.end():])):
                    hits.append(passage.project(*m.span(), "keep", "庭审角色", 112))
    for prefix in _BANK_PREFIX.finditer(text):
        number = NUMBER_GROUP.match(text, prefix.end())
        if number:
            hits.extend(_identifier_values(text, *number.span(), "bank_account", "账号上下文", 94, protected,
                                           minimum_length=8))
    # International dialing syntax can also occur directly in running prose.
    for m in INTERNATIONAL.finditer(text):
        value = m[0]
        if ("\n" in value or "\r" in value or not (
                value.startswith("+") or value.startswith("00") and re.match(r"00\d{1,3}[ (（-]", value))):
            continue
        digits = re.sub(r"\D", "", value)
        length = len(digits) - (2 if value.startswith("00") else 0)
        if 8 <= length <= 15 and not re.match(r"(?:元|万|%)", text[m.end():m.end()+1]):
            hits.append(Hit(*m.span(), "mobile", "国际电话号码", 90))
    for value in NUMBER_GROUP.finditer(text):
        if GROUPED_CARD.fullmatch(value[0]) and _luhn_ok(re.sub(r"\D", "", value[0])):
            hits.append(Hit(*value.span(), "bank_account", "分组卡号", 92))

    hits.extend(Hit(m.start(1), m.end(1), "tail", "尾号字段", 99) for m in TAIL.finditer(text))
    hits.extend(protected)
    # A directly adjoining value needs the full 18-character shape; the legacy
    # labelled pattern also supports a separated (and sometimes spaced) value.
    for match in INLINE_CREDIT.finditer(text):
        if _USCC.fullmatch(match[1]):
            hits.append(Hit(*match.span(1), "uscc", "统一社会信用代码", 112))
    for match in _LABELED_USCC.finditer(text):
        code = re.sub(r"\s", "", match[1]).upper()
        if (_USCC.fullmatch(code) and not re.search(r"[\r\n]", match[1])
                and not re.match(r"[A-Za-z0-9]", text[match.end(1):match.end(1) + 1])):
            hits.append(Hit(*match.span(1), "uscc", "统一社会信用代码", 112))
    for match in structural_candidates(text):
        kind = STRUCTURAL.get(match.category)
        if kind and match.auto_replace and not re.search(r"[\r\n\t]", match.text):
            hit = Hit(match.start, match.end, kind, match.notes or match.category, 86)
            hits.append(case_number_boundary(text, hit) if stage >= QwenRules.ADDRESS_AND_PROSE_BOUNDARIES else hit)
    for i, hit in enumerate(hits):
        if hit.kind == "case_number" and (suffix := CASE_SUFFIX.match(text, hit.end)):
            hits[i] = replace(hit, end=suffix.end())
    if stage >= QwenRules.EXPLICIT_CONTACTS:
        if csv_input:
            hits.extend(_contact_column_hits(text, layout, protected))
        for field in EXPLICIT_CONTACT.finditer(text):
            hits.extend(_explicit_contact_values(text, field.end(), len(text), "明确的电话或传真字段", protected))
    if stage >= QwenRules.ANSWER_IDENTIFIERS:
        hits.extend(answer_identifier_hits(text, layout.answers, protected))
    if stage >= QwenRules.IDENTIFIERS:
        hits[:] = _qwen_identifiers(text, hits, stage=stage, protected=protected)
    return layout


def case_number_boundary(text, hit):
    """Keep a recognized arbitration number and leave the preceding act in prose."""
    if hit.kind == hit.reason == "case_number":
        for verb in reversed(list(CASE_PROSE.finditer(text, hit.start, hit.end))):
            if ARBITRATION_VALUE.fullmatch(text, verb.end(), hit.end):
                return replace(hit, start=verb.end())
    return hit


def _qwen_identifiers(text, hits, *, stage=QwenRules.IDENTIFIERS, protected=()):
    plate_text = text.translate(PLATE_WIDTH)
    plate_text = re.sub(r"[a-z]+", lambda m: m[0].upper(), plate_text)
    for match in MASKED_PLATE_VALUE.finditer(plate_text):
        if re.search(r"[*＊×]", match[0]):
            yield Hit(*match.span(), "keep", "已隐名车牌", 113)
    for match in _PLATE.finditer(plate_text):
        if not re.search(r"[\r\n]", match[0]):
            yield Hit(*match.span(), "plate", "车牌号", 92)
    for pattern, reason in ((MASKED_EMAIL, "已隐名邮箱"), (MASKED_ADDRESS_CORE, "已隐名地址核心")):
        for match in pattern.finditer(text):
            if pattern is MASKED_ADDRESS_CORE or MASK_SYMBOL.search(match[0].split("@", 1)[0]):
                end = match.end()
                if stage >= QwenRules.RECOVERY and pattern is MASKED_ADDRESS_CORE:
                    if tail := re.search(r"[ \t]*\d+(?:号|栋|室)", match[0]):
                        end = match.start() + tail.start()
                yield Hit(match.start(), end, "keep", reason, 113)
    for match in REFERENCE_NUMBER.finditer(text):
        yield Hit(*match.span(), "keep", "非敏感编号", 113)
    parallel_cases = list(PARALLEL_CASE.finditer(text))
    for m in parallel_cases:
        # Keep the enumeration sign and shared suffix, so the two slots remain readable.
        yield Hit(*m.span("first"), "case_number", "并列案号", 111, identity_value=m["first"] + "号")
        for value in re.finditer(r"\d+", m["rest"]):
            a, b = value.span()
            yield Hit(m.start("rest") + a, m.start("rest") + b, "case_number", "并列案号", 111,
                      identity_value=m["prefix"] + value[0] + "号")
    if stage >= QwenRules.EXPLICIT_IDENTIFIERS:
        hits = (*hits, *_explicit_identifier_hits(text, plate_text, protected, stage=stage))
    for hit in hits:
        raw = hit.value(text)
        mask_value = raw.split("@", 1)[0] if hit.kind == "email" else raw
        # X is ordinary data in plates, credit codes and email addresses.
        # Numeric fields can still use repeated X as an explicit mask.
        masked = MASK_SYMBOL.search(mask_value) or hit.kind in NUMBER_KINDS and NUMERIC_X_MASK.search(mask_value)
        if hit.kind in NUMBER_KINDS | {"uscc", "email"} and masked:
            yield replace(hit, kind="keep", reason="已隐名号码", priority=113)
            continue
        if (hit.kind in {"id_card", "bank_account"} and hit.priority <= 94
                and re.search(r"[A-Za-z][A-Za-z0-9_-]*$", text[max(0, hit.start-32):hit.start])):
            continue
        if hit.kind == "case_number":
            if any(hit.start < parallel.end() and parallel.start() < hit.end for parallel in parallel_cases):
                continue
            if lead := ARBITRATION_LEAD.match(raw):
                rest = raw[lead.end():]
                tail = re.search(r"(?:[\u3400-\u9fff]{0,8}仲[\u3400-\u9fff]{0,6})?[（(〔【]\d{4}", rest)
                if not tail:
                    continue
                hit = replace(hit, start=hit.start + lead.end() + tail.start())
        yield hit


def language_rules(text: str) -> list[Hit]:
    result = []
    for item in suspect_candidates(text):
        if item.category not in {"person", "organization", "address"}:
            continue
        if ROLE.fullmatch(item.text) or TITLE.fullmatch(item.text):
            continue
        if item.reason in {"org_suffix_unanchored", "address_label"}:
            continue
        start = item.start
        priority = 65
        if item.category == "organization":
            # An upstream suffix match can start before the actual organization.
            verbs = list(re.finditer(r"让我给|委托给|交给|转给|发送给|发给|签约方为|来自", item.text))
            if verbs:
                start += verbs[-1].end()
            priority = 58
        result.append(Hit(start, item.end, item.category, item.reason, priority))
    return result

# In running prose, a city/district followed by a road and street number
# gives a complete address even if the model only recognizes the city.
STREET_ADDRESS = re.compile(
    r"(?:[\u3400-\u9fff]{2,8}(?:省|自治区))?"
    r"(?:[\u3400-\u9fff]{2,8}市|[\u3400-\u9fff]{2,8}(?:区|县))"
    r"(?:[\u3400-\u9fff]{1,8}(?:区|县|旗|镇|街道)){0,3}"
    r"[\u3400-\u9fff0-9]{1,16}(?:路|街|巷|大道|弄)[ \t　]*[0-9]+(?:号楼|号|弄)"
    rf"(?:{ADDRESS_UNIT}){{0,5}}"
)
ADDRESS_INTRO = re.compile(r"位于|住在|送至|地址为|设在|居住[于的]|[该本](?:区|县|市|镇|村)|在|到了?|往|从|去")
DELIVERY_INTRO = re.compile(rf"居住(?:在|于)|住在|住址为|地址为|位于|寄往|寄至|{MOVE_TO}")

RESIDENCE_START = re.compile(
    r"(?:(?:住所地|户籍地址|居住地址)[ \t]*[：:]?|住所[ \t]*[：:])[ \t]*(?:并非|并?不是|并?不在|应为|位于|[为是在])?[ \t]*"
    r"|(?:^|[，,；;。\n])[ \t]*现?住(?!所|院|过)(?:在|于)?"
)
QWEN_RESIDENCE_START = re.compile(
    RESIDENCE_START.pattern.replace(r"现?住(?!所|院|过)(?:在|于)?",
                                    r"现?住(?!所|院|过)(?:址)?[ \t]*[：:]?[ \t]*(?:在|于)?")
)
STREET_NAME = r"[一-鿿A-Za-z0-9]{1,14}?(?:大道|大街|道路|路|街|巷|弄|环[东西南北]段)"
STREET_PART = re.compile(STREET_NAME)
ROAD_DIRECTION = re.compile(r"(?:以[东西南北]|[东西南北](?:侧|段|面))")
CROSSING = re.compile(rf"与{STREET_NAME}交(?:叉|会)口(?:向[东西南北]\d+米(?:路[东西南北])?)?")
RESIDENCE_SITE = re.compile(rf"[一-鿿A-Za-z0-9]{{1,16}}?(?:{PREMISE_TYPE}|公馆|院内|办公楼|住宅楼)|(?:办公|住宅)楼")
RESIDENCE_UNIT = re.compile(
    rf"(?:{ROOM_IDENTIFIER}|\d+号院|\d+[-－]\d+层|\d+内(?=\d+层)|\d+(?:、\d+)+室|{ADDRESS_COMPONENT})"
)
RESIDENCE_STOP = re.compile(
    rf"[，,。；;！？!?（）()\r\n：:《》的在]|{ADDRESS_CLAUSE}|并(?:于|向)|"
    r"住院|住过|曾在|来到|走到|离开|前去|到达|参加|要求|称其|购买|上班"
)


def residence_end(text, start):
    """Read a residence statement from its value edge, retaining only delivery components."""
    stop = RESIDENCE_STOP.search(text, start)
    limit = stop.start() if stop else len(text)
    pos = start
    for stem, _, _, end in administrative_parts(text[start:limit]):
        if PLACE_BREAK.match(stem) or re.search(r"[从与向由]", stem):
            break
        pos = start + end
    if text.endswith("街道", start, pos) and text[pos:limit] == "办":
        return limit
    if pos > start and re.fullmatch(r"[东西南北](?:侧|面)?", text[pos:limit]):
        return limit
    road = STREET_PART.match(text, pos, limit)
    if road:
        crossing = CROSSING.match(text, road.end(), limit)
        pos = crossing.end() if crossing else road.end()
        direction = ROAD_DIRECTION.match(text, pos, limit)
        if direction:
            pos = direction.end()
            # A residence can be described by two bounding roads and a named site.
            other = STREET_PART.match(text, pos + 1, limit) if text.startswith("、", pos) else None
            side = ROAD_DIRECTION.match(text, other.end(), limit) if other else None
            if side:
                pos = side.end()
                site = re.fullmatch(r"[一-鿿A-Za-z0-9]{2,14}?(?:中心|大厦|广场|园区)", text[pos:limit])
                if site and not PLACE_BREAK.match(site[0]) and not ADDRESS_BREAK.search(site[0]):
                    pos = limit
    while pos < limit:
        part = RESIDENCE_UNIT.match(text, pos, limit) or RESIDENCE_SITE.match(text, pos, limit)
        if not part or PLACE_BREAK.match(part[0]) or re.search(r"[与向由]", part[0]):
            break
        pos = part.end()
    if pos == start:
        return start
    # Street or village names may follow the house number in the filed address.
    if text.endswith("号", start, pos):
        street = STREET_PART.fullmatch(text, pos, limit)
        if street:
            pos = street.end()
    return pos


def street_addresses(text: str, *, stage=QwenRules.LEGACY) -> list[Hit]:
    result = []
    residence = QWEN_RESIDENCE_START if stage >= QwenRules.BOUNDARIES else RESIDENCE_START
    for intro in residence.finditer(text):
        start = intro.end()
        if not (AREA.match(text, start) or STREET_PART.match(text, start)):
            continue
        end = residence_end(text, start)
        if end > start:
            # Both parsers start at the field value. Equal priority lets the
            # complete confirmed span win when either grammar reads farther.
            result.append(Hit(start, end, "address", "住所陈述中的地址", 100))
    # A locative verb supplies the left edge even when the city is omitted.
    for intro in DELIVERY_INTRO.finditer(text):
        start = intro.end()
        part = ROAD_VALUE.match(text, start) or PREMISE.match(text, start)
        if part and not ADDRESS_BREAK.search(text, start, part.end()):
            end = delivery_end(text, part.end(), len(text))
            if end > part.end() or part.re is ROAD_VALUE:
                result.append(Hit(start, end, "address", "叙述中的投递地址", 87))
    for match in STREET_ADDRESS.finditer(text):
        names = list(ADDRESS_INTRO.finditer(match[0].split("市", 1)[0]))
        a = match.start() + (names[-1].end() if names else 0)
        if "的" in text[a:match.end()]:
            continue
        if len(text[a:match.end()]) >= 6:
            end = delivery_end(text, match.end(), len(text))
            result.append(Hit(a, end, "address", "街路门牌", 58 if stage >= QwenRules.BOUNDARIES else 87))
    return result
