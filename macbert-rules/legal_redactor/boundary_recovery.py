"""Recover full spans when the text confirms the missing address or unit."""

import re
from collections import defaultdict
from dataclasses import replace

from .case_context import MASKED_MARK
from .case_fields import Hit, PREMISE_TYPE, RESIDENCE_STOP, administrative_parts, residence_end
from .case_locations import ADDRESS_TRANSACTION
from .case_phrases import territorial_names, territorial_prefixes
from .case_profile import QWEN_REASONS
from .organization_context import CLAUSE_BREAK, QUOTED_TITLE


RESIDENCE_REASONS = {"住所陈述中的地址", "住所", "住所地", "住址", "现住址", "户籍地址", "居住地址"}
UNIT_REASONS = {"地域与直属单位全称", "具名地方机构全称", "定位语境中的完整地点"}
ADDRESS_NUMBER = r"[0-9]{1,6}(?:[-－][0-9]{1,6})?(?:号院|号(?:之[一二三四五六七八九十0-9]+)?|栋|幢|单元|室|房|楼|层)"
ADDRESS_COMPONENT = r"[一-鿿]{0,10}?(?:村屯|自然村|村|屯|坊|巷|弄|街|路|组|小区|花园|大厦)"
RESIDENCE_TAIL = re.compile(rf"(?:{ADDRESS_COMPONENT}|{ADDRESS_NUMBER}){{1,8}}")
ADDRESS_NUMBER_RE = re.compile(ADDRESS_NUMBER)
RESIDENCE_ACTION = re.compile(r"后(?:又)?(?:到|去)|(?:又|并)(?:到|去)|(?:开车|驾车|乘车)(?:到|去|向)")
UNIT_TAIL = re.compile(r"交通警察大队|交通管理局|交通警察支队|综合执法(?:支队|大队)|行政复议(?:中心|办公室)|组织部")
UNIT_PARENT = re.compile(r"公安(?:分)?局$|文化市场$|人民政府$|(?:党委|[市县区]委)$")

LOCAL_UNIT = re.compile(
    r"(?:^|[，,；;。\r\n])(?:(?:接到?指令后|接警后|经查|经核查)[ \t]*)?"
    r"(?P<name>(?P<stem>[一-鿿]{2,6}?)(?:派出所|市场监督管理所))"
    r"(?=民警|接警|出警|作为本案(?:的)?办理机构|依法(?:办理|处理|调查)|进行了受案调查)"
)
LOCAL_UNIT_LEAD = re.compile(r"^(?:本案|当事人|申请人|被申请人|原告|被告|以上|相关|当地|所属|辖区|附近|所有|该|各|由|向|从|在|经)")
NON_NAME_STEM = re.compile(r"[在向与由被的了着]|辖区|属地|附近|相关|他[们都]|同时|每次")
NOTARY = re.compile(r"[一-鿿]{2,8}?公证处(?=于|出具|作出|办理)")
NOTARY_LEAD = re.compile(r"(?:提交|向|经|委托|依据|根据)[ \t]*$")

BUILDING_ITEM = r"[0-9]{1,3}(?:[-－][0-9]{1,3})?"
BUILDING_LIST = rf"{BUILDING_ITEM}(?:[ \t]*、[ \t]*{BUILDING_ITEM}){{1,15}}"
BUILDING_LIST_FIELD = re.compile(
    rf"(?:(?:花园|花苑|小区|嘉苑|家园|公寓)[ \t]*(?P<estate>{BUILDING_LIST})[ \t]*号楼"
    rf"|主楼[ \t]*(?P<main>{BUILDING_LIST})[ \t]*[#＃](?=[ \t]*(?:防水|屋面|漏水|维修)))"
)
BUILDING_REUSE = re.compile(rf"项目内容[：:][ \t]*(?P<items>{BUILDING_LIST})(?=屋面|天沟)")
BUILDING_ITEM_RE = re.compile(BUILDING_ITEM)
ADDRESS_FIELD_REASONS = RESIDENCE_REASONS | {"地址", "单位地址"}
ADDRESS_INDEX = r"[0-9一二三四五六七八九十百零〇]{1,6}"
FIELD_TAIL = re.compile(
    rf"(?:[ \t　]*{ADDRESS_NUMBER}|{ADDRESS_COMPONENT}|{ADDRESS_INDEX}组|"
    rf"(?:(?:东|西|南|北|主|副)塔)?{ADDRESS_INDEX}(?:(?:至|[-－]){ADDRESS_INDEX})?(?:楼|层)){{1,8}}(?:门面)?"
    rf"|门面|[一-鿿]{{1,10}}(?:路|街)与[一-鿿]{{1,10}}(?:路|街)交(?:汇|叉)处"
)
FIELD_TAIL_DETAIL = re.compile(rf"(?:号|栋|幢|室|房|楼|层|{ADDRESS_INDEX}组|门面|交(?:汇|叉)处)$")
FIELD_TAIL_ACTION = re.compile(r"[ \t　]*(?:到|去|前往|返回|驶往|搬到|成立)")
MARKET_OFFICE = re.compile("市场监督管理所")
OFFICE_STEM = re.compile(r"[一-鿿]{2,6}")
OFFICE_CUT = re.compile(
    r"(?P<role>转(?:交|给|至)|移(?:交|送)|交(?:办|由|给)|责成|委托|加盖|"
    r"(?:印章|处置单位|办理单位)[ \t]*(?:为|[:：]))"
    r"(?:(?:其)?派出机构)?[ \t]*[“「\"]?"
    r"|要求|通知|派出机构|[，,。；;、！!？?：:\r\n“「\"]"
)
OFFICE_NON_NAME = re.compile(
    r"^(?:有关|地方|本地|各地|所在|上级|下级|同级|立即|尽快|依法|前往|路过|途经|去到|去看)"
)
OFFICE_RIGHT = re.compile(
    r"(?:已|未|随即|当即|随后)?(?:依法)?(?:予以)?(?:受理|处理|办理|调查|核查|立案|出具|作出)"
    r"|于\d{4}年|(?:作为|属于)[一-鿿]{0,12}?(?:办理机构|派出机构)"
)
DELIVERY_NUMBER = r"[0-9]{1,6}[ \t　]*(?:号楼|号|栋|幢|单元|室|房|楼|层|排)"
DELIVERY_SITE = rf"[一-鿿A-Za-z0-9·]{{1,18}}?(?:{PREMISE_TYPE}|商业楼|写字楼)"
DELIVERY_LEVEL = rf"(?:(?:裙楼|[东西南北])?{ADDRESS_INDEX}[ \t　]*(?:楼|层))"
DELIVERY_DETAIL = re.compile(
    rf"[ \t　]*(?:{DELIVERY_SITE}|{DELIVERY_NUMBER}|{DELIVERY_LEVEL}){{1,6}}(?:商铺|门面)?"
)
DELIVERY_END = re.compile(r"(?:[0-9一二三四五六七八九十][ \t　]*(?:号楼|号|栋|幢|室|房|楼|层|排))(?:商铺|门面)?$")
BARE_ROOM = re.compile(r"[ \t　]*(?:[0-9]{1,4}[-－])?[0-9]{2,5}")
SHOP_NUMBER = re.compile(r"[-－]?[0-9]{1,6}[ \t　]*号(?:商铺|门面)")
BUILDING_END = re.compile(rf"(?:{PREMISE_TYPE}|号楼|栋|幢|单元)$")
ADDRESS_VALUE_LEAD = re.compile(r"(?:户籍住址|住址|住所地?|地址|住在|居住于)[ \t　]*[：:]?[ \t　]*$")
CONTAINED_ADDRESS_REASONS = {"叙述中的房室", "定位语境中的完整地点"}
GROUP_DOOR = re.compile(rf"[一-鿿]{{1,8}}?(?:村|屯|庙|里|队){DELIVERY_NUMBER}")
NUMBERED_COMPLEX = re.compile(r"[一-鿿A-Za-z·]{2,12}[0-9]{1,4}号楼[0-9]{1,5}(?:室|房)")


def _residence_tail(text, start, end):
    return (end - start <= 36 and not RESIDENCE_STOP.search(text, start, end)
            and not RESIDENCE_ACTION.search(text, start, end)
            and ADDRESS_NUMBER_RE.search(text, start, end) and RESIDENCE_TAIL.fullmatch(text, start, end))


def _field_tail(text, start, end):
    return (end - start <= 36 and not RESIDENCE_STOP.search(text, start, end)
            and not RESIDENCE_ACTION.search(text, start, end)
            and not FIELD_TAIL_ACTION.match(text, start, end)
            and FIELD_TAIL.fullmatch(text, start, end)
            and FIELD_TAIL_DETAIL.search(text, start, end))


def _same_start_extension(text, whole, part, address_fields):
    if whole.kind == "address":
        return part.kind == "address" and (
            part.reason in RESIDENCE_REASONS and _residence_tail(text, part.end, whole.end)
            or address_fields and part.priority == 100 and part.reason in ADDRESS_FIELD_REASONS
            and (part.value_limit is None or whole.end <= part.value_limit)
            and _field_tail(text, part.end, whole.end)
        )
    return (part.reason in UNIT_REASONS and UNIT_PARENT.search(part.value(text))
            and UNIT_TAIL.fullmatch(text, part.end, whole.end)
            and any(administrative_parts(whole.value(text).removeprefix("中共"))))


def _boundary_blockers(candidates, kind):
    return [hit for hit in candidates if hit.kind == "keep" or hit.kind != kind and hit.priority >= 90]


def _overlap(blockers, start, end):
    return any(hit.start < end and start < hit.end for hit in blockers)


def boundary_extensions(text, candidates, *, address_fields=False, organizations_only=False):
    """Let a verified longer model span compete at the short span's priority."""
    short_by_start = defaultdict(list)
    reasons = UNIT_REASONS
    if not organizations_only:
        reasons = reasons | (ADDRESS_FIELD_REASONS if address_fields else RESIDENCE_REASONS)
    for hit in candidates:
        if hit.reason in reasons:
            short_by_start[hit.start].append(hit)
    kinds = ("organization",) if organizations_only else ("address", "organization")
    blockers = {kind: _boundary_blockers(candidates, kind) for kind in kinds}
    for hit in candidates:
        if hit.reason not in QWEN_REASONS or hit.kind not in kinds:
            continue
        for short in short_by_start.get(hit.start, ()):
            if hit.end <= short.end or hit.priority >= short.priority:
                continue
            if (_same_start_extension(text, hit, short, address_fields)
                    and not _overlap(blockers[hit.kind], short.end, hit.end)):
                yield replace(hit, priority=short.priority, reason="同起点的完整住址" if hit.kind == "address" else "同起点的完整机关")


def address_has_safe_boundary(value):
    return (len(value) <= 64 and not MASKED_MARK.search(value) and not RESIDENCE_STOP.search(value)
            and not RESIDENCE_ACTION.search(value) and not ADDRESS_TRANSACTION.search(value))


LOCATIVE_LEAD = re.compile(r"(?:位于|住在|回到?|到了?|在|住|寄往|送至)[ \t　]*$")
DIRECTIONAL_ROOM = re.compile(r"[东西南北中]户[0-9]{2,6}室")


def model_address_structure(text, candidates):
    """Require a model location and independently parse the missing components."""
    model = {h.start: h for h in candidates if h.kind == "address" and h.reason in QWEN_REASONS}
    blockers = _boundary_blockers(candidates, "address")
    for room in candidates:
        if room.reason != "正文独立室号" or not DIRECTIONAL_ROOM.fullmatch(room.value(text)):
            continue
        detail = model.get(room.start + 2)
        if detail and detail.end == room.end and not _overlap(blockers, room.start, room.end):
            yield replace(room, priority=max(room.priority, detail.priority), reason="房室前的户向")

    for hit in model.values():
        if not hit.value(text).endswith(("市", "区", "县", "镇", "乡", "街道")):
            continue
        if not LOCATIVE_LEAD.search(text, max(0, hit.start - 8), hit.start):
            continue
        fragment = text[hit.start:hit.start + 64]
        for area in territorial_names(fragment):
            end = hit.start + area.end
            if area.start or area.reason != "连续辖区及聚落" or end <= hit.end:
                continue
            # A second model span starting inside the verified village name
            # can confirm an address that was split around one village-name character.
            next_hit = model.get(hit.end + 1)
            if (next_hit and next_hit.start < end <= next_hit.end
                    and fragment[:area.end].endswith("村") and next_hit.value(text).endswith(("侧", "面"))):
                end = next_hit.end
            if address_has_safe_boundary(text[hit.start:end]) and not _overlap(blockers, hit.start, end):
                yield replace(hit, end=end, reason="定位语境中的连续辖区")


def _complete_delivery(value):
    return bool(DELIVERY_END.search(value) and DELIVERY_DETAIL.fullmatch(value))


def _address_contains_detail(text, long, short):
    if long.start == short.start and short.reason in ADDRESS_FIELD_REASONS:
        tail = text[short.end:long.end]
        return ((short.value_limit is None or long.end <= short.value_limit)
                and (_complete_delivery(tail) or (
                    BUILDING_END.search(short.value(text))
                    and (BARE_ROOM.fullmatch(tail) or SHOP_NUMBER.fullmatch(tail))
                ) or (
                    GROUP_DOOR.fullmatch(tail)
                    and any(stop == short.end - short.start for _, _, _, stop in administrative_parts(short.value(text)))
                )))
    if short.reason == "定位语境中的完整地点" and long.start < short.start and long.end == short.end:
        return (ADDRESS_VALUE_LEAD.search(text, max(0, long.start - 12), long.start)
                and DELIVERY_END.search(long.value(text))
                and any(long.start + stop > short.start for _, _, _, stop in administrative_parts(long.value(text))))
    value = long.value(text)
    return (short.reason == "叙述中的房室" and (
        _complete_delivery(value)
        or DELIVERY_END.search(value) and any(administrative_parts(value)) and residence_end(value, 0) == len(value)
        or text[long.start - 1:long.start] in {"（", "("} and text[long.end:long.end + 1] in {"）", ")"}
        and NUMBERED_COMPLEX.fullmatch(value)
    ))


def complete_address_hits(text, candidates, *, include_same_start=False):
    """Compare an address against all compatible short candidates in one pass."""
    addresses = [h for h in candidates if h.kind == "address"]
    fragments = [h for h in addresses if h.reason in ADDRESS_FIELD_REASONS | CONTAINED_ADDRESS_REASONS]
    blockers = _boundary_blockers(candidates, "address")
    for hit in addresses:
        if hit.reason not in QWEN_REASONS:
            continue
        safe = address_has_safe_boundary(hit.value(text)) and not _overlap(blockers, hit.start, hit.end)
        best = None
        for part in fragments:
            if (part.priority <= hit.priority or part.start < hit.start or part.end > hit.end
                    or (part.start, part.end) == (hit.start, hit.end)):
                continue
            if (include_same_start and part.start == hit.start and part.reason in ADDRESS_FIELD_REASONS
                    and _same_start_extension(text, hit, part, True) and not _overlap(blockers, part.end, hit.end)):
                rank = (part.priority, True)
            elif safe and _address_contains_detail(text, hit, part):
                rank = (part.priority, False)
            else:
                continue
            if best is None or rank > best:
                best = rank
        if best:
            priority, same_start = best
            reason = "同起点的完整住址" if same_start else "有边界依据的完整地址"
            yield replace(hit, priority=priority, reason=reason)


def named_local_units(text):
    if not any(word in text for word in ("派出所", "市场监督管理所", "公证处")):
        return
    titles = [m.span() for m in QUOTED_TITLE.finditer(text)]
    spans = [m.span("name") for m in LOCAL_UNIT.finditer(text) if not NON_NAME_STEM.search(m["stem"])]
    if "公证处" in text:
        for a, b, _ in territorial_prefixes(text):
            if NOTARY_LEAD.search(text, max(0, a - 6), a) and (office := NOTARY.match(text, b)):
                spans.append((a, office.end()))
    for a, b in sorted(set(spans)):
        value = text[a:b]
        if (not MASKED_MARK.search(value) and not LOCAL_UNIT_LEAD.match(value)
                and not CLAUSE_BREAK.search(value) and not any(lo <= a < hi for lo, hi in titles)):
            yield Hit(a, b, "organization", "具名机构及办理语境", 56)


def market_office_hits(text):
    """Build the full name locally, then look for evidence of the office's role."""
    if "市场监督管理所" not in text:
        return
    titles = [m.span() for m in QUOTED_TITLE.finditer(text)]
    for suffix in MARKET_OFFICE.finditer(text):
        head_end, end = suffix.span()
        window_start = max(0, head_end - 24)
        cuts = list(OFFICE_CUT.finditer(text, window_start, head_end))
        cut = cuts[-1] if cuts else None
        if cut is None and window_start:
            continue
        head_start = cut.end() if cut else 0
        raw_head = text[head_start:head_end]
        stem = raw_head.lstrip(" \t　")
        start = head_end - len(stem)
        if (not OFFICE_STEM.fullmatch(stem) or LOCAL_UNIT_LEAD.match(stem)
                or OFFICE_NON_NAME.match(stem) or NON_NAME_STEM.search(stem)
                or MASKED_MARK.search(stem) or CLAUSE_BREAK.search(stem)
                or any(lo <= start < hi for lo, hi in titles)):
            continue
        if cut and cut["role"] or OFFICE_RIGHT.match(text, end):
            yield Hit(start, end, "organization", "具名机关及本处办理依据", 56)


def listed_buildings(text):
    """Read a number list with a building label, or its explicit project reuse."""
    references = set()
    for match in BUILDING_LIST_FIELD.finditer(text):
        key = match.lastgroup
        if key == "estate":
            references.add(tuple(m[0] for m in BUILDING_ITEM_RE.finditer(match[key])))
        yield from _building_hits(text, *match.span(key))
    for match in BUILDING_REUSE.finditer(text):
        a, b = match.span("items")
        if tuple(m[0] for m in BUILDING_ITEM_RE.finditer(text, a, b)) in references:
            yield from _building_hits(text, a, b)


def _building_hits(text, start, end):
    for item in BUILDING_ITEM_RE.finditer(text, start, end):
        yield Hit(*item.span(), "address", "有楼号依据的并列楼栋", 56)
