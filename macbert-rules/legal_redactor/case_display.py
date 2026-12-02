"""Readable case aliases. Use confirmed geography, organizational function and local case numbering."""
from __future__ import annotations

from functools import lru_cache
import re

from pypinyin import Style, lazy_pinyin

from .case_fields import ADDRESS_DETAIL, ORG_END, PREMISE, TITLE, administrative_parts
from .case_organizations import BRANCH_TYPE, NUMBERED_TYPE, OFFICE_TYPE, PARTY_OFFICE, PUBLIC_NAMES, REGIONAL_UNIT
from .suspects import COMPOUND_SURNAMES, has_surname

ROAD = re.compile(r"([\u3400-\u9fffA-Za-z]{1,16}?)(大道|街道|路|街|巷|弄)")
BUSINESS = re.compile(r"(贸易|物流|饮食服务|健康管理|商贸|矿业|机电|理工)(有限公司|有限责任公司|公司|学院|大学)$")
BRANCH_NAME = re.compile(rf"(.+?(?:银行|集团|公司|学院|大学|医院))(.+?)({BRANCH_TYPE})")
PUBLIC_BANKS = {form: (short[0] if short else name) for name, short, _ in PUBLIC_NAMES
                if name.endswith("银行") for form in (name, *short)}


def allocate_display(base, number, used, text):
    while True:
        code = f"【{base}{number or ''}】"
        if code not in used and code not in text:
            used.add(code)
            return code
        number += 1


def assign_person_displays(names, known, used, text):
    next_number = {}
    for name in names:
        if name not in known:
            base, _ = display_base("person", name, "人员")
            code = allocate_display(base, next_number.get(base, 1), used, text)
            next_number[base] = int(code[1 + len(base):-1]) + 1
            known[name] = code


@lru_cache(maxsize=1024)
def _letter(stem: str) -> str:
    # Pass the word, so that the local pronunciation dictionary can resolve
    # place names such as 重庆 and 长春. Do not copy unrecognized characters.
    syllables = lazy_pinyin(stem, style=Style.FIRST_LETTER, errors="default")
    if syllables and re.fullmatch("[a-zA-Z]", syllables[0][:1]):
        return syllables[0][0].upper()
    return ""


def _areas(value: str, areas, parts) -> tuple[str, int]:
    labels, end = [], 0
    for stem, suffix, _, stop in administrative_parts(value):
        if labels and suffix == "小区":
            break
        # The phrase dictionary defaults to the surname reading for 长宁.
        initial = "C" if stem == "长宁" else _letter(stem)
        raw = stem + suffix
        if raw not in areas:
            label = initial + suffix
            index = 1
            while label in areas.values():
                label = f"{initial}{index}{suffix}"
                index += 1
            areas[raw] = label
        parts[raw] = areas[raw]
        labels.append(areas[raw])
        end = stop
    return "".join(labels), end


def _known_short_area(value, areas, parts, *, complete=False):
    matches = [(name, label) for name, label in areas.items()
               if name.endswith(("市", "省", "区", "县"))
               and (value == name[:-1] if complete else value.startswith(name[:-1]))]
    if len(matches) == 1:
        name, label = matches[0]
        parts[name] = label
        return label, len(name) - 1
    return "", 0


def display_base(kind: str, value: str, fallback: str, *, areas=None, parts=None) -> tuple[str, int]:
    """Return the display stem and the first collision number (0 omits it)."""
    if kind == "person" and has_surname(value) and not TITLE.fullmatch(value) and not re.search("[·・]", value):
        surname = value[:2] if value.startswith(COMPOUND_SURNAMES) else value[0]
        return surname + "某", 0
    if kind not in {"address", "organization"}:
        return fallback, 1
    areas = {} if areas is None else areas
    parts = {} if parts is None else parts
    if kind == "organization" and (office := PARTY_OFFICE.fullmatch(value)):
        label, end = _areas(office["region"], areas, parts)
        if end == len(office["region"]):
            return label + office["unit"], 0
    if kind == "organization" and (branch := BRANCH_NAME.fullmatch(value)):
        parent, region, unit = branch.groups()
        label, end = _areas(region, areas, parts)
        if not label:
            label, end = _known_short_area(region, areas, parts, complete=True)
        if label and end == len(region):
            parent_type = ORG_END.search(parent)
            parent_label = PUBLIC_BANKS.get(parent) or (_letter(parent) + parent_type[0] if parent_type else "机构")
            return parent_label + label + unit, 0
    area, end = _areas(value, areas, parts)
    if kind == "organization":
        if not area:
            area, end = _known_short_area(value, areas, parts)
        body = value[end:]
        if area:
            if REGIONAL_UNIT.fullmatch(body):
                return area + body, 0
            if business := BUSINESS.search(body):
                return area + business[0], 0
        unit = ORG_END.search(value) or re.search(rf"(?:{OFFICE_TYPE}|{NUMBERED_TYPE})$", value)
        if unit:
            body = value[end:unit.start()]
            if area and body in {"", "人民"}:
                return area + unit[0], 0
            stem = body or value[:unit.start()]
            initial = _letter(stem)
            if initial and initial + unit[0] != value:
                return initial + unit[0], 0
        initial = _letter(value)
        return (initial + fallback, 0) if initial else (fallback, 1)
    if not area:
        area, end = _known_short_area(value, areas, parts, complete=True)
    if area and end == len(value):
        return area, 0
    if area:
        return area + "地址", 1
    road = ROAD.match(value)
    if road:
        return _letter(road[1]) + road[2] + "地址", 1
    if ADDRESS_DETAIL.fullmatch(value.strip()):
        return "房址", 1
    site = PREMISE.match(value)
    if site:
        return _letter(site[1]) + site[2] + "地址", 1
    if re.fullmatch(r"[\u3400-\u9fff]{2,12}", value):
        initial = _letter(value)
        if initial:
            return initial + "地", 0
    return fallback, 1
