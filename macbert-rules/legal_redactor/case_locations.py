"""Extend place and organization candidates when the adjacent text determines their boundaries."""
from __future__ import annotations

from bisect import bisect_right
import re

from .case_organizations import BRANCH_TYPE, OFFICE_TYPE, ORDINAL, NUMBERED_TYPE, REGIONAL_UNIT, public_units
from .case_profile import QwenRules, is_model_hit
from .case_fields import (
    ADDRESS_BREAK, ADDRESS_DETAIL, LAYOUT_COUNT, NOTE, PREMISE_TYPE, ROOM_IN_PROSE, Hit,
    address_end, administrative_parts, delivery_end,
)


FORMAL_COMPANY = re.compile(r"(?:股份有限公司|有限责任公司|有限公司)$")
PARTY_LEAD = re.compile(r"(?:原告|被告|第三人|甲方|乙方|委托方)\s*$")
BRANCH = re.compile(r"(?:分校|校区|分院|分公司|分店|门店|支行|分行)$")
PARENT_ORG = re.compile(r"(?:大学|学院|医院|有限公司|有限责任公司|银行)$")
PUBLIC_OFFICE = re.compile(
    r"(?:[（(][A-Za-z][A-Za-z .'-]{0,35}[）)])?"
    rf"(?:人民法院(?:赔偿委员会|审判委员会)|{OFFICE_TYPE}|法院|{BRANCH_TYPE}|{ORDINAL}{NUMBERED_TYPE})"
)
JUDICIAL_COMMITTEE = re.compile(r"最高人民法院(?:赔偿委员会|审判委员会)")
GEO_JOIN = re.compile(r"联邦")
COMPANY_DEFINITION = re.compile(r"[\u3400-\u9fffA-Za-z0-9]{2,22}?公司(?=[（(]\s*以下(?:简称|称))")
NAMED_PLATFORM = re.compile(
    r"(?:在|通过|经由)([\u3400-\u9fffA-Za-z0-9]{2,12}?(?:网|平台))"
    r"(?=上(?:开设|开店|下单|发布|销售))"
)
GENERIC_PLATFORM = {"互联网", "因特网", "网络平台", "电商平台", "交易平台", "社交平台"}

ADMIN_LEVEL = {"省": 0, "自治区": 0, "自治州": 1, "市": 1, "区": 2, "县": 2, "街道": 3,
               "镇": 3, "乡": 3, "村": 4}
ADMIN_SUFFIXES = "|".join(ADMIN_LEVEL)
ADMIN_PART = re.compile(rf"([\u3400-\u9fff]{{1,6}}?)({ADMIN_SUFFIXES})")
ADMIN_END = re.compile(rf"(?:{ADMIN_SUFFIXES})$")
ADDRESS_EDGE = re.compile(r"$|[\s、，。；！？,.;!?）)》]|范围|境内|附近|辖内|办理|设立|登记")
DELIVERY_SITE_END = re.compile(rf"(?:大道|街道|路|街|巷|弄|{PREMISE_TYPE}|\d号)$")
ADDRESS_SITE = re.compile(
    r"[\u3400-\u9fff0-9]{1,12}?(?:大道|路|街|巷)"
    r"[\u3400-\u9fffA-Za-z0-9]{0,8}?(?:营业厅|服务大厅|办事大厅)"
)
PLACE_SEPARATOR = re.compile(r"^(?:的|由|向|对|从|与|以及|位于|经营|征收|批准|设立|申请|实施|人民政府)")
LOCATION_START = re.compile(r"(?:位于|居住(?:的|于)|住在|到达|从|在|到了?|去)(?:[本该](?:区|县|市|镇|村))?")
LOCATION_END = re.compile(r"[，,。；;！？!?、\r\n]|$")
ADDRESS_TRANSACTION = re.compile(r"购买|购置|出售|承租|转租")
LOCATED_SITE = re.compile(r"(?:市场|停车场|车库|\d号|\d室|大厦)$")
ROOM_CONTEXT = re.compile(r"(?:楼|层|的|在|至|到|进|从|往|是)\s*$")
FORMAL_OFFICE = re.compile(
    r"(?:^|[，,。；;：:\r\n])([\u3400-\u9fff]{2,8}?(?:市|区|县)"
    r"(?:(?:人民)?法院|公安局(?:交通警察|刑事侦查)?支队(?:[\u3400-\u9fff]{2,5}大队)?))"
    r"(?=受理|审理|判决|裁定|作出|出具|认定|发出|[，,。；;：:\r\n]|$)"
)


def _address_end(text: str, place: Hit, positions: list[int]) -> int:
    admin = ADMIN_END.search(text[place.start:place.end])
    if admin is None:
        return place.end
    end = place.end
    level = ADMIN_LEVEL[admin[0]]
    while not PLACE_SEPARATOR.match(text[end:end+4]):
        part = ADMIN_PART.match(text, end)
        if part is None or ADMIN_LEVEL[part[2]] <= level:
            break
        following = bisect_right(positions, end)
        anchored = following > 0 and positions[following - 1] == end
        if not anchored and len(part[1]) > 3:
            break
        if following < len(positions) and positions[following] < part.end():
            break
        end = part.end()
        level = ADMIN_LEVEL[part[2]]
    site = None if PLACE_SEPARATOR.match(text[end:end+4]) else ADDRESS_SITE.match(text, end)
    following = bisect_right(positions, end)
    if site and (following == len(positions) or positions[following] >= site.end()):
        return site.end()
    return end if ADDRESS_EDGE.match(text, end) else place.end


SITE_PARKING = re.compile(
    r"(?=(?:在|位于|从|于|到|至)(?P<site>(?:[一-鿿]{1,8}?(?:省|市|区|县)){0,3}"
    r"[一-鿿]{1,12}?(?:交易市场|市场|小区|广场|大厦|大楼)"
    r"[一-鿿]{0,8}?(?:[ \t]*的)?[ \t]*"
    r"(?:\d+|[一二两三四五六七八九十]+)[ \t]*(?:楼|层)[ \t]*(?:停车场|停车库|车库)))"
)
SITE_ACTION = re.compile(r"位于|坐落|居住|前往|进入|走到|送到|来到|离开|赶到|乘车|步行")

ORG_START = re.compile(r"[在向][ \t]*")
ORG_LINK = re.compile(r"的|由|从|与|向|以及|位于|设在|来到|前往|属于|收到|要求|申请|代表|提起|"
                      r"办理|出具|联系|工作|设有|有一|一家|关于|根据|按照|判决|裁定|原告|被告")
LOCAL_OFFICE = re.compile(rf"(?:{OFFICE_TYPE}|(?P<station>[一-鿿]{{0,5}}?)派出所|(?:精神|专科)?病院)")
TRADE_UNIT = re.compile(r"[一-鿿A-Za-z0-9]{2,14}?经营部")
OFFICE_BRANCH = re.compile(r"办公室|(?:[一-鿿]{1,5})?登记处")
COMPANY_DEPT = re.compile(rf"{ORDINAL}[一-鿿]{{0,4}}?部")


def department_end(text, end):
    branch = OFFICE_BRANCH.match(text, end)
    if branch and not ORG_LINK.search(branch[0]) and not PLACE_SEPARATOR.match(branch[0]):
        return branch.end()
    return end


def organization_boundaries(text, places, organizations):
    """Compose a named parent and its adjacent unit. End before the holder's role."""
    starts = set(places)
    starts.update(m.end() for m in ORG_START.finditer(text))
    for start in sorted(starts):
        pos = start
        for stem, _, _, offset in administrative_parts(text[start:start+48]):
            if (ORG_LINK.search(stem) or PLACE_SEPARATOR.match(stem)
                    or pos == start and start not in places and len(stem) > 3):
                break
            pos = start + offset
        if pos == start:
            continue
        office = LOCAL_OFFICE.match(text, pos)
        if not office and text[pos:pos+1] in ADMIN_LEVEL:
            # In a compound locality name the last character before the
            # institutional suffix can be the actual administrative level.
            office = LOCAL_OFFICE.match(text, pos+1)
        if office and not (ORG_LINK.search(office["station"] or "") or PLACE_SEPARATOR.match(office["station"] or "")):
            yield Hit(start, department_end(text, office.end()), "organization", "地域与直属单位全称", 96)
        elif start in places and (trade := TRADE_UNIT.match(text, pos)):
            if not ORG_LINK.search(trade[0]) and not PLACE_SEPARATOR.match(trade[0]):
                yield Hit(start, trade.end(), "organization", "地域与经营单位全称", 89)
    for org in organizations:
        value = org.value(text)
        end = org.end
        if value.endswith("事务所"):
            locality = places.get(end)
            if locality:
                end = locality.end
            if text.startswith("分所", end):
                yield Hit(org.start, end + 2, "organization", "事务所与分所", 96)
        elif value.endswith("公司") and (department := COMPANY_DEPT.match(text, end)):
            yield Hit(org.start, department.end(), "organization", "公司与编号部门", 96)


def location_boundaries(text: str, predicted: list[Hit], language: list[Hit], fields: list[Hit],
                        *, stage=QwenRules.LEGACY) -> list[Hit]:
    """Use recognized components and formal suffixes to propose complete intervals."""
    places = {h.start: h for h in predicted if h.kind == "address"}
    positions = sorted(places)
    preceding = {h.end: h for h in places.values()}
    organizations = [h for h in predicted if h.kind == "organization"]
    result = list(organization_boundaries(text, places, organizations))
    for lead in LOCATION_START.finditer(text):
        start = lead.end()
        # A locative verb can establish a start when the following phrase has
        # both an administrative level and the structure of a concrete site.
        if not ADMIN_PART.match(text, start):
            continue
        limit = LOCATION_END.search(text, start, start + 64)
        end = address_end(text, start, limit.start() if limit else min(len(text), start + 64))
        if (end > start and LOCATED_SITE.search(text[start:end])
                and (stage < QwenRules.ADDRESS_AND_PROSE_BOUNDARIES
                     or not ADDRESS_TRANSACTION.search(text, start, end))):
            result.append(Hit(start, end, "address", "定位语境中的完整地点", 87))
    for room in ROOM_IN_PROSE.finditer(text):
        if ROOM_CONTEXT.search(text[max(0, room.start()-5):room.start()]) and not LAYOUT_COUNT.match(text, room.end()):
            result.append(Hit(*room.span(), "address", "叙述中的房室", 63))
    known_spans = {(h.start, h.end) for h in (*predicted, *fields)
                   if h.kind in {"organization", "address"}}
    for a, b in public_units(text, known_spans):
        result.append(Hit(a, b, "organization", "具名地方机构全称", 95))
    for office in FORMAL_OFFICE.finditer(text):
        a, b = office.span(1)
        priority = 68
        if stage >= QwenRules.BOUNDARIES:
            lead = re.match(r"(?:已经|业经|经)(?=[一-鿿]{2,}(?:市|区|县))", office[1])
            if lead:
                a += lead.end()
            priority = 58
        result.append(Hit(a, b, "organization", "行政地名与机关全称", priority))
    # Keep structure authoritative about the field and notes. A model's longer
    # place span can supply a site name which the delivery grammar did not know.
    for field in fields:
        if field.kind != "address" or field.value_limit is None:
            continue
        i = bisect_right(positions, field.start - 1)
        for at in positions[i:bisect_right(positions, field.end)]:
            place = places[at]
            if (field.end < place.end <= field.value_limit
                    and not ADDRESS_BREAK.search(text, field.end, place.end)):
                result.append(Hit(field.start, place.end, "address", field.reason, field.priority))
    for place in places.values():
        value = place.value(text)
        end = max((stop for _, _, _, stop in administrative_parts(value)), default=0)
        if end and REGIONAL_UNIT.fullmatch(value[end:]):
            result.append(Hit(place.start, place.end, "organization", "地域与机构类型", 69))
        admin = ADMIN_END.search(text[place.start:place.end])
        if admin:
            limit = LOCATION_END.search(text, place.end, place.end + 64)
            end = address_end(text, place.end, limit.start() if limit else min(len(text), place.end + 64),
                              level=ADMIN_LEVEL[admin[0]])
            if (end > place.end and LOCATED_SITE.search(text[place.end:end])
                    and (stage < QwenRules.ADDRESS_AND_PROSE_BOUNDARIES
                         or not ADDRESS_TRANSACTION.search(text, place.end, end))):
                result.append(Hit(place.start, end, "address", "地点后的具名场所或门牌", 87))
        if DELIVERY_SITE_END.search(text[place.start:place.end]):
            full = delivery_end(text, place.end, len(text))
            if full > place.end:
                result.append(Hit(place.start, full, "address", "地点后的门牌楼室", 86))
        end = _address_end(text, place, positions)
        if end > place.end:
            result.append(Hit(place.start, end, "address", "连续行政区划或道路地点", 67))

        office = PUBLIC_OFFICE.match(text, place.end)
        if office:
            result.append(Hit(place.start, office.end(), "organization", "地名与机关全称", 68))
        join = GEO_JOIN.match(text, place.end)
        following = places.get(join.end()) if join else None
        office = PUBLIC_OFFICE.match(text, following.end) if following else None
        if office:
            result.append(Hit(place.start, office.end(), "organization", "地名与法院全称", 69))
        definition = None if PLACE_SEPARATOR.match(text[place.end:place.end+4]) else COMPANY_DEFINITION.match(text, place.end)
        if definition and not any(place.end <= h.start < definition.end() for h in organizations):
            result.append(Hit(place.start, definition.end(), "organization", "公司简称前的全称", 68))

    for match in JUDICIAL_COMMITTEE.finditer(text):
        result.append(Hit(*match.span(), "organization", "法定机关委员会", 68))
    for match in NAMED_PLATFORM.finditer(text):
        if (match[1] not in GENERIC_PLATFORM and "的" not in match[1]
                and not match[1].startswith(("某", "该", "本", "我", "其", "你"))):
            result.append(Hit(*match.span(1), "organization", "具名平台", 66))

    for hit in (*language, *predicted):
        if hit.kind != "organization":
            continue
        value = text[hit.start:hit.end]
        if hit.reason == "org_suffix" and FORMAL_COMPANY.search(value):
            left = text[max(0, hit.start-10):hit.start]
            conflicting_span = any(
                item.start < hit.end and hit.start < item.end
                and (item.kind == "person"
                     or item.kind == "organization" and (item.start != hit.start or item.end > hit.end))
                for item in predicted
            )
            if PARTY_LEAD.search(left) and not conflicting_span:
                result.append(Hit(hit.start, hit.end, "organization", "诉讼角色后的公司全称", 68))
        if not is_model_hit(hit, stage):
            continue
        if BRANCH.search(value) and any(
            inner.kind == "organization" and inner.start == hit.start and inner.end < hit.end
            and PARENT_ORG.search(text[inner.start:inner.end])
            for inner in language
        ):
            result.append(Hit(hit.start, hit.end, "organization", "机构全称含分支", 68))
        branch = places.get(hit.end)
        if FORMAL_COMPANY.search(value) and branch and text.startswith("店", branch.end):
            area = preceding.get(hit.start)
            start = area.start if area and ADMIN_END.search(text[area.start:area.end]) else hit.start
            result.append(Hit(start, branch.end + 1, "organization", "公司与门店全称", 69))
    # A room in parentheses belongs to the preceding address in ordinary
    # prose too. Keep the punctuation if the parentheses also carry a note.
    for place in (*fields, *places.values(), *result):
        if place.kind != "address":
            continue
        note = NOTE.match(text, place.end)
        if not note:
            continue
        if ADDRESS_DETAIL.fullmatch(note[1].strip()):
            result.append(Hit(place.start, note.end(), "address", place.reason, place.priority))
        else:
            for item in re.finditer(r"[^，,、；;]+", note[1]):
                value = item[0].strip()
                if ADDRESS_DETAIL.fullmatch(value):
                    a = note.start(1) + item.start() + item[0].index(value)
                    result.append(Hit(a, a + len(value), "address", "括号内楼室", place.priority))
    return result
