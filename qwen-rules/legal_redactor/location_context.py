"""Recover bounded location mentions using evidence from the source text."""

from collections import defaultdict
import re

from .case_context import MASKED_MARK
from .case_fields import Hit, REFERENCE_LEAD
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
