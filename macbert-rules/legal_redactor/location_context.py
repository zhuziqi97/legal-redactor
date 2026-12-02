"""Recover bounded location mentions using evidence from the source text."""

from collections import defaultdict
import re

from .case_context import MASKED_MARK
from .case_fields import Hit, REFERENCE_LEAD
from .case_phrases import vocabulary
from .case_profile import QWEN_REASONS


WORK_SITE = re.compile(
    r"(?:我们|他们|我方|施工人员)[ \t]*在(?P<place>[一-鿿]{2,4}?)"
    r"(?P<work>(?:做|进行|开展)(?:一个|一项)?(?:工厂工程|厂房(?:屋顶)?(?:翻建|改建|改造|修缮)|"
    r"屋顶(?:翻建|改建|改造|修缮)))(?!前|后|时|以前|之后|之前|期间|的时候)"
)
AREA_TAIL = re.compile(
    r"在(?P<place>[一-鿿]{2,8}?(?:新区|开发区|园区|街道|镇|县|区))(?=范围内|辖区内)"
)
NAMED_UNIT_SUFFIX = re.compile(r"公司|集团|工厂|单位|委员会|事务所")
UNSPECIFIED_PLACE = re.compile(r"(?:那里|这里|附近|一起|当地|现场|工地|厂区|厂房)|[某这那该本其].*")
MASKED_BUILDING = re.compile(
    r"(?:安置|住在|坐落于|地址[为：:])[ \t　]*"
    r"(?P<site>[一-鿿]{2,22}(?:楼|大厦)[A-Za-z]座)"
    r"[0-9]{1,4}(?:[-－][0-9]{1,4}){1,2}[-－][Xx×*＊]+号(?=房屋|住房|[，。；\r\n]|$)"
)
RESEARCH_PROJECT = re.compile(
    r"(?P<place>[一-鿿]{2})(?P<project>[A-Z][A-Z0-9]{0,7}[*＊×]{1,6}项目)"
    r"(?=(?:的(?:技术|知识产权)产出|研[发制]过程|执行期间|过程中|时))"
)
CHAINAGE = r"[Kk][0-9]{1,5}\+[0-9]{1,3}(?:[mM])?"
HIGHWAY_DIRECTION = r"[一-鿿]{2,6}方向"
HIGHWAY_NAME_CHAR = r"(?:(?![在往的向])[一-鿿])"
HIGHWAY_POSITION = re.compile(
    rf"(?:(?:^|[，,。；;、\r\n])[ \t　]*(?:证明)?|在|证明|行驶的)[ \t　]*"
    rf"(?P<value>(?!证明)(?:{HIGHWAY_NAME_CHAR}{{2,5}}市)?{HIGHWAY_NAME_CHAR}{{2,6}}高速(?:公路)?[ \t　]*"
    rf"(?:{CHAINAGE}[ \t　]*往{HIGHWAY_DIRECTION}|{HIGHWAY_DIRECTION}[ \t　]*{CHAINAGE}))"
    rf"(?=[ \t　]*(?:行驶|实施|路段|处|时|的路段|固定式|[，,。；;、\r\n]|$))"
)


def highway_positions(text, predicted, selected):
    """Join a bounded highway location when the model confirms a component."""
    matches = list(HIGHWAY_POSITION.finditer(text))
    if not matches:
        return
    addresses = [h for h in predicted if h.kind == "address" and h.reason in QWEN_REASONS]
    for match in matches:
        a, b = match.span("value")
        if not any(a <= h.start < h.end <= b for h in addresses):
            continue
        overlaps = [h for h in selected if h.start < b and a < h.end]
        if any(h.kind != "address" or h.start < a or h.end > b for h in overlaps):
            continue
        if not any(h.start == a and h.end == b for h in overlaps):
            yield Hit(a, b, "address", "高速公路方向与桩号", max((h.priority for h in overlaps), default=60))


def masked_building_prefixes(text, predicted):
    addresses = {(h.start, h.end): h for h in predicted if h.kind == "address" and h.reason in QWEN_REASONS}
    for match in MASKED_BUILDING.finditer(text):
        start, end = match.span("site")
        whole = addresses.get((start, match.end()))
        if whole and not MASKED_MARK.search(match["site"]):
            yield Hit(start, end, "address", "已隐名房号前的具名楼座", whole.priority)


def research_project_locations(text, selected):
    matches = list(RESEARCH_PROJECT.finditer(text))
    if not matches:
        return
    exact_addresses = {(h.start, h.end) for h in selected if h.kind == "address"}
    confirmed = {m[0] for m in matches if m.span("place") in exact_addresses}
    if not confirmed:
        return
    regions, _, _, _ = vocabulary()
    for match in matches:
        if match[0] not in confirmed or match["place"] + "省" not in regions:
            continue
        a, b = match.span("place")
        if not any(h.start < b and a < h.end for h in selected):
            yield Hit(a, b, "address", "同文研发项目中的地域", 58)


def may_change_locations(text):
    return any(pattern.search(text) for pattern in (WORK_SITE, AREA_TAIL))


def location_context_hits(text, predicted, selected):
    """Add independent locations while leaving selected neighboring spans intact."""
    work_sites = defaultdict(list)
    for match in WORK_SITE.finditer(text):
        place = match["place"]
        if not UNSPECIFIED_PLACE.fullmatch(place) and not NAMED_UNIT_SUFFIX.search(place):
            work_sites[place].append(match)
    for place, matches in work_sites.items():
        # Distinct descriptions provide corroboration. An organization or a
        # person's name with the same text elsewhere makes the reference ambiguous.
        if len({match["work"] for match in matches}) < 2:
            continue
        if (re.search(re.escape(place) + r"(?:" + NAMED_UNIT_SUFFIX.pattern + ")", text)
                or any(h.kind in {"person", "organization"} and h.value(text) == place for h in (*predicted, *selected))):
            continue
        for match in matches:
            a, b = match.span("place")
            if not any(h.start < b and a < h.end for h in selected):
                yield Hit(a, b, "address", "同文施工地点复现", 58)

    organizations = {h.end: h for h in selected if h.kind == "organization"}
    for match in AREA_TAIL.finditer(text):
        left = organizations.get(match.start())
        if not left:
            continue
        a, b = match.span("place")
        place = match["place"]
        if (REFERENCE_LEAD.match(place) or MASKED_MARK.search(place) or UNSPECIFIED_PLACE.fullmatch(place)
                or any(h.start < b and a < h.end for h in selected)):
            continue
        if any(h.kind == "address" and h.reason in QWEN_REASONS
               and left.start <= h.start < left.end and h.end == b for h in predicted):
            yield Hit(a, b, "address", "机构后独立辖区边界", 61)
