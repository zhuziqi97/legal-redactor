"""Local organization policy. Match complete mentions before applying keep decisions."""
from bisect import bisect_right
import re

# Canonical name, confirmed independent forms, basis for preservation.
PUBLIC_NAMES = (
    ("中国人民银行", (), "试用口径"),
    ("中国建设银行", ("建设银行",), "试用口径"),
    ("中国共产党", ("中共",), "试用口径"),
    *((f"中华人民共和国{short}", (short,), "国发〔2023〕5号")
      for short in ("司法部", "教育部", "财政部", "公安部")),
)
PUBLIC_FORMS = {form for name, short, _ in PUBLIC_NAMES for form in (name, *short)}
GENERIC_OFFICE = re.compile(r"(?:[本该]?[省市区县乡镇]?(?:人民政府|政府|人大|政协)|公安机关|派出所|监委)")
OFFICE_TYPE = (r"(?:(?:中级|高级|基层)?人民法院|人民检察院|人民政府|公安局|教育局|"
               r"监察委员会|监委|看守所|(?:政协|人大)(?:委员会|常委会)?|图书馆)")
NUMBERED_TYPE = r"(?:中学|小学|学校|大学|学院|医院|监狱)"
ORDINAL = r"第[零〇一二两三四五六七八九十百\d]+"
REGIONAL_UNIT = re.compile(rf"(?:{OFFICE_TYPE}|法院|(?:{ORDINAL})?{NUMBERED_TYPE}|分行|支行|分公司|分院|分校)")
BRANCH_TYPE = r"(?:分行|支行|分公司|分院|分校)"
PUBLIC_PATTERN = re.compile("|".join(map(re.escape, sorted(PUBLIC_FORMS, key=len, reverse=True))))
LOCAL_BRANCH = re.compile(r"(?P<region>[一-鿿]{2,8}?(?:省|市|县|区))(?P<unit>分行|支行)")
CLAUSE_JOIN = re.compile(r"与|以及|或者|的|向|前往|办理|位于|设在")
PARTY_OFFICE = re.compile(r"(?:中共|中国共产党)(?P<region>[一-鿿]{2,12}?(?:省|市|区|县))(?P<unit>委员会|委)")


def independent_forms(text):
    """Index protected spellings for partial model hits, without blocking enclosing names."""
    return {m.start(): m.end() for m in PUBLIC_PATTERN.finditer(text)}


def within_public_form(start, end, spans, starts):
    index = bisect_right(starts, start) - 1
    return index >= 0 and end <= spans[starts[index]]


def public_units(text, known_spans):
    for bank in PUBLIC_PATTERN.finditer(text):
        if not bank[0].endswith("银行"):
            continue
        branch = LOCAL_BRANCH.match(text, bank.end())
        if branch and not CLAUSE_JOIN.search(branch["region"]):
            full = bank.start(), branch.end()
            if full in known_spans or branch.span("region") in known_spans or branch.span() in known_spans:
                yield full
    for match in PARTY_OFFICE.finditer(text):
        if not CLAUSE_JOIN.search(match["region"]):
            yield match.span()
