"""Prepare editable position decisions and render/apply them against one snapshot."""
from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from dataclasses import replace
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from .case_context import (
    answer_names,
    choose,
    definitions,
    eligible_names,
    identity_evidence,
    names_in_statements,
    MASKED_MARK,
    PERSON_ALIAS,
)
from .case_fields import (
    Hit, NUMBER_KINDS, PERSON_VALUE, PLATE_WIDTH, TITLE, WIDTH, administrative_parts, language_rules, read_fields, street_addresses,
    local_rooms, organization_value, prose_rooms, typical_name_form,
)
from .case_display import allocate_display, assign_person_displays, display_base
from .case_phrases import complete_phrases, named_unit_end, vocabulary
from .case_locations import SITE_ACTION, SITE_PARKING, department_end, location_boundaries
from .case_organizations import GENERIC_OFFICE
from .boundary_recovery import (
    boundary_extensions, complete_address_hits,
    listed_buildings, market_office_hits, model_address_structure, named_local_units,
)
from .case_profile import PROCEDURAL_ROLE, QwenRules, is_model_hit, rules_for_model
from .location_context import (
    highway_positions, location_context_hits, masked_building_prefixes, may_change_locations, research_project_locations,
)
from .organization_context import (
    complete_english_organizations, may_change_organizations, organization_context_hits, organization_sentence_hits,
)
from .patterns import _id18_checksum_ok
from .person_context import confirmed_correspondents, correspondence_mention
from .suspects import has_surname

LABELS = {
    "person": "人员", "organization": "机构", "address": "地址", "id_card": "证件",
    "mobile": "电话", "bank_account": "账号", "tail": "尾号", "case_number": "案号",
    "number": "号码", "social": "社交账号", "nickname": "昵称", "email": "邮箱", "uscc": "信用代码",
    "plate": "车牌",
}
DEFAULT_MODEL = Path.home() / ".local/share/legal-redactor/otter"
PERSON_ACTION = re.compile(r"表示|同意|拒绝|承认|否认|签字|签署|随后|称|说")
BODY_PART = re.compile(r"(?:头|面|颈|肩|胸|背|腹|腿)部|手臂")
PERSON_ROLE = re.compile(r"(?:被告人?|原告|上诉人|申请人|证人)[：:\s]*$")
SIGNED_WITH = re.compile(r"(?:又|重新|再次)*(?:签订|签署|签了)(?:了)?(?:一份|该|上述)?(?:协议|合同)")
VILLAGE_LEAD = re.compile(r"(?:从|在|到|去|住|籍贯[：:]?|乡|镇|县)[ \t]*$")
VILLAGE_TAIL = re.compile(r"村|人|其家|家(?:中|里)|出来|离开|出发|[，。；、！？\s]|$")
WORK_UNIT = re.compile(
    r"(?:[\u3400-\u9fff]{2,16}?(?:管理局|监管局|知识产权局|人民法院|人民检察院|公安局|部|厅))"
    r"(?:[\u3400-\u9fff]{2,18}?(?:委员会|中心|部|司|局|处|科|室|所)){1,4}"
)
GENERIC_ORG = re.compile(
    r"(?:[一-鿿]{0,3}(?:科技孵化器|食品|物流|置业发展|科技|贸易|建筑|投资))?"
    r"(?:股份有限公司|有限责任公司|有限公司|公司|企业)|[一-鿿]{0,4}(?:省|[市县区])?法院"
)
ORG_LEAD = re.compile(r"^(?:由|在|向|对|往|到|为|系|已经|经)")
ORG_AFTER_LEAD = re.compile(r"^(?:实际)?(?:承运|负责|受理|审理|出具|作出|认定|办理|工作|就职|任职|签订|签署|提交|申请|支付|付款|贷款|就医)")
KINSHIP_LEAD = re.compile(r"^(?:其(?:子女|丈夫|妻子|[子女父母])|丈夫|妻子|[长次]子|[长次]女)")
COMPANY_END = re.compile(r"股份有限公司|有限责任公司|有限公司|分公司|公司")
NAMED_BRANCH_ROLE = re.compile(
    r"(?:原告|被告|上诉人|被上诉人|申请人|被申请人|第三人)[：: \t]*"
    r"(?P<name>(?P<place>[一-鿿]{2,8}?)分公司)(?![一-鿿]*(?:股份有限公司|有限责任公司))"
)


def _read_json(path: Path, default=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def write_text(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=path.parent, delete=False) as file:
        tmp = Path(file.name)
        try:
            file.write(text)
            file.close()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def write_json(path: Path, data):
    write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def document_dir(case: Path, doc: str) -> Path:
    if not doc or doc in {".", ".."} or re.search(r'[/\\:\x00-\x1f]', doc):
        raise ValueError("材料编号不能为空，且须为单个目录名。")
    return case / "本地工作" / doc


def _registry_path(case: Path) -> Path:
    return case / "本地工作" / "案内编号.json"


def read_registry(case: Path):
    return _read_json(_registry_path(case), {"revision": 0, "objects": {}})


def _normalized(kind: str, value: str, identity=None):
    if kind == "number" and identity == "plate":
        return re.sub(r"[· \t　]", "", value.translate(WIDTH).translate(PLATE_WIDTH)).upper()
    if kind == "address":
        # Compare typography only inside one recognized address. Keep distinct
        # buildings, house numbers and gaps between independent digit groups.
        value = value.translate(WIDTH).replace("（", "(").replace("）", ")")
        value = re.sub(r"(?<=市|省|县|区)[，,](?=[\u3400-\u9fff])", "", value)
        value = re.sub(r"(?<![零〇一二两三四五六七八九十百千万])([一二两三四五六七八九])(?=[ \t]*(?:楼|层))",
                       lambda floor: str(" 一二三四五六七八九".index(floor[1].replace("两", "二"))), value)
        return re.sub(r"(?<=[\u3400-\u9fff])[ \t　]+|[ \t　]+(?=[\u3400-\u9fff])", "", value)
    if kind in NUMBER_KINDS:
        raw = value.translate(WIDTH)
        digits = re.sub(r"[\s()（）－—-]", "", raw).upper()
        if kind == "mobile" and digits.startswith("00") and len(digits) > 6:
            return "+" + digits[2:]
        return digits
    if kind == "case_number":
        return re.sub(r"[ \t]", "", value.translate(WIDTH).replace("（", "(").replace("）", ")"))
    if kind == "uscc":
        return re.sub(r"\s", "", value).upper()
    return value


def _complete_number(kind, raw, reason):
    if kind in {"tail", "number"} or reason == "分机":
        return False
    value = _normalized(kind, raw)
    if kind == "id_card":
        return bool(re.fullmatch(r"\d{15}", value) or _id18_checksum_ok(value))
    if kind == "mobile":
        return bool(re.fullmatch(r"\+\d{8,15}|1[3-9]\d{9}|0\d{9,11}|[48]00\d{7}", value))
    return bool(re.fullmatch(r"\d{8,22}", value))


class Objects:
    def __init__(self, registry, displays, text, doc):
        self.records = {key: dict(value) for key, value in registry.items()}
        self.names = dict(displays)
        self.text = text
        self.doc = doc
        self.next_id = max((int(key) for key in self.records), default=0) + 1
        self.by_key = {}
        self.areas = {}
        for item in self.records.values():
            self.areas.update(item.get("areas", {}))
        for item in self.records.values():
            if item["kind"] == "address" and re.fullmatch(r"[【][A-Z][0-9]*(?:省|市|区|县)[】]", item["replacement"]):
                self.areas[item["value"]] = item["replacement"][1:-1]
        for key, item in self.records.items():
            if item["kind"] == "person" and not item.get("scope"):
                self.names.setdefault(item["value"], item["replacement"])
            identity = item.get("identity")
            self.by_key.setdefault((item["kind"], _normalized(item["kind"], item["value"], identity),
                                    identity, item.get("scope")), key)
        self.used = {item["replacement"] for item in self.records.values()} | set(self.names.values())

    def get(self, kind, raw, identity=None, *, section=None, person_display=None):
        value = _normalized(kind, raw, identity)
        scope = None if section is None else self.doc if section == 0 else f"{self.doc}/{section}"
        key = kind, value, identity, scope
        if key not in self.by_key:
            objid = str(self.next_id)
            self.next_id += 1
            parts = {}
            if kind == "person":
                replacement = person_display or self.names[value]
            else:
                label = "车牌" if kind == "number" and identity == "plate" else LABELS[kind]
                base, number = display_base(kind, value, label, areas=self.areas, parts=parts)
                replacement = allocate_display(base, number, self.used, self.text)
            self.records[objid] = {
                "kind": kind, "value": value, "identity": identity,
                "replacement": replacement,
                "scope": scope,
            }
            if parts:
                self.records[objid]["areas"] = parts
            self.by_key[key] = objid
        elif person_display:
            self.records[self.by_key[key]]["replacement"] = person_display
        return self.by_key[key]


def _confirmed_person_displays(objects, resolved, evidence):
    identities = defaultdict(dict)
    for record in objects.records.values():
        if record["kind"] == "person" and record.get("identity"):
            identities[record["value"]].setdefault(record["identity"], record["replacement"])
    for hit, kind, target, link in resolved:
        if kind == "person":
            identity = evidence.get((hit.start, hit.end))
            if identity:
                identities[target].setdefault(identity, None)

    codes = {}
    for name, values in identities.items():
        assigned = set()
        for identity, existing in values.items():
            code = existing or objects.names.get(name)
            if code in assigned:
                base, index = display_base("person", name, "人员")
                code = allocate_display(base, max(index, 1), objects.used, objects.text)
            assigned.add(code)
            codes[name, identity] = code
    return codes, {name for name, values in identities.items() if len(values) > 1}


def _repeatable_organization(text, hit, evidence):
    value = hit.value(text)
    return (
        (hit.start, hit.end) in evidence
        and not (hit.start and text[hit.start - 1] in "*×＊某XxＸｘ")
        and not (MASKED_MARK.search(value) or GENERIC_ORG.fullmatch(value) or PROCEDURAL_ROLE.fullmatch(value)
                 or GENERIC_OFFICE.fullmatch(value) or ORG_LEAD.match(value))
        and re.fullmatch(r"(?:[^（）()，,。；;：:\r\n]|（[^（）()\r\n]+）|\([^（）()\r\n]+\))+", value)
    )


def organization_boundaries(text, predicted):
    for hit in predicted:
        if hit.kind != "organization":
            continue
        name = hit.value(text)
        suffix = COMPANY_END.match(text, hit.end)
        if (suffix and len(name) >= 2 and not organization_value(name)
                and not PROCEDURAL_ROLE.fullmatch(name) and organization_value(name + suffix[0])):
            yield Hit(hit.start, suffix.end(), hit.kind, "具名商号连同公司后缀", hit.priority + 1)
    if "分公司" in text:
        for match in NAMED_BRANCH_ROLE.finditer(text):
            if match["place"] in vocabulary()[3] or match["place"] in vocabulary()[0]:
                yield Hit(*match.span("name"), "organization", "诉讼角色后的具名分公司", 61)


def document_occurrences(text, hits, layout, *, stage=QwenRules.LEGACY, predicted=(), rules=(), model_keeps=()):
    """Correct a second occurrence using values independently established in this document."""
    sections = sorted(set(layout.sections))
    scope = lambda at: bisect_right(sections, at)
    known_people = {h.value(text) for h in hits if h.kind == "person" and h.priority >= 65}
    organizations = defaultdict(set)
    villages = set()
    evidence = {(h.start, h.end) for h in predicted if h.kind == "organization"}
    evidence.update((h.start, h.end) for h in rules if h.kind == "organization" and h.priority >= 95)
    for hit in hits:
        raw = hit.value(text)
        if hit.kind == "organization" and (
            _repeatable_organization(text, hit, evidence) if stage >= QwenRules.OCCURRENCES
            else hit.priority >= 65 or organization_value(raw)
        ):
            organizations[raw].add(scope(hit.start))
        if hit.kind == "address":
            villages.update(stem for stem, suffix, _, _ in administrative_parts(raw)
                            if suffix == "村" and len(stem) >= 2)
    person_names = {h.value(text) for h in hits if h.kind == "person"}
    correspondents = (confirmed_correspondents(text, hits, predicted)
                      if stage >= QwenRules.PERSON_CORRESPONDENCE else set())
    values = sorted(person_names | organizations.keys() | villages | {v + "村" for v in villages},
                    key=lambda value: (-len(value), value))
    if not values:
        return []
    positions = [h.start for h in hits]
    extra = []
    kept_positions = [h.start for h in model_keeps]
    repeated_keeps = defaultdict(list)
    completions = defaultdict(list)
    for match in re.finditer("|".join(map(re.escape, values)), text):
        a, b = match.span()
        i = bisect_right(positions, a) - 1
        current = hits[i] if i >= 0 and a < hits[i].end else None
        value = match[0]
        left = text[max(0, a - 24):a]
        if value.isascii() and ((left and left[-1:].isascii() and left[-1:].isalnum())
                                or (text[b:b+1].isascii() and text[b:b+1].isalnum())):
            continue
        if (value in known_people and current and current.kind == "organization"
                and (current.start, current.end) == (a, b) and current.priority < 65
                and (PERSON_ROLE.search(left) or PERSON_ACTION.match(text, b))):
            extra.append(Hit(a, b, "person", "全文登记姓名与人物陈述", 74))
        elif scope(a) in organizations.get(value, ()) and not (current and current.kind == "organization"
                                                             and current.start <= a < b < current.end):
            if stage >= QwenRules.OCCURRENCES:
                if (left[-1:] and left[-1:] in "*×＊某XxＸｘ"
                        or current and (current.start, current.end) == (a, b)):
                    continue
                i = bisect_right(kept_positions, a) - 1
                if i >= 0 and b <= model_keeps[i].end:
                    repeated_keeps[value].append(a)
                    continue
                if (stage >= QwenRules.ORGANIZATIONS and current and current.kind == "person"
                        and current.priority == 60 and current.start == a
                        and (current.end == b or COMPANY_END.fullmatch(text[current.end:b]))
                        and value.endswith("公司")):
                    extra.append(Hit(a, b, "organization", "同文已确认的公司全称", 61))
                    continue
            end = department_end(text, b) if value.endswith(("政府", "局", "委员会", "法院")) else b
            end = max(end, named_unit_end(text, a, b))
            hit = Hit(a, end, "organization", "全称与直属部门" if end > b else "全文全称",
                      (57 if end > b else 56) if stage >= QwenRules.OCCURRENCES else (96 if end > b else 62))
            if stage >= QwenRules.OCCURRENCES:
                completions[value].append(hit)
            else:
                extra.append(hit)
        elif (value in villages or value.endswith("村") and value[:-1] in villages) and VILLAGE_TAIL.match(text, b):
            inside_address = current and current.kind == "address" and current.start <= a < b <= current.end
            if not inside_address and (VILLAGE_LEAD.search(left) or text.startswith(("人", "其家"), b)):
                extra.append(Hit(a, b, "address", "全文村名", 66))
        elif value in person_names:
            if (value in correspondents and not current
                    and (i + 1 == len(positions) or b <= positions[i + 1])
                    and correspondence_mention(text, a, b)):
                extra.append(Hit(a, b, "person", "同文已确认的邮件当事人", 61))
                continue
            if (stage >= QwenRules.RECOVERY and left.endswith("与") and SIGNED_WITH.match(text, b)
                    and not current and re.fullmatch(r"[一-鿿]{2,}", value)
                    and not MASKED_MARK.search(value) and typical_name_form(value)):
                extra.append(Hit(a, b, "person", "已识别的签约人复现", 61))
            if (current and current.kind == "person" and current.start == a and current.end < b
                    and has_surname(value) and (value in known_people or PERSON_ROLE.search(left))):
                extra.append(Hit(a, b, "person", "全文姓名边界", 74))
            elif value in known_people and (
                (a == 0 or text[a-1] in "\r\n。！？；，：:") and PERSON_ACTION.match(text, b)
                or BODY_PART.match(text, b)
                or any(m.end() == len(left) for m in PERSON_ALIAS.finditer(left))
            ):
                extra.append(Hit(a, b, "person", "全文姓名", 64))
            elif current and current.kind == "person" and is_model_hit(current, stage) and (
                current.start <= a < b <= current.end and (a, b) != (current.start, current.end)
                and text[b:current.end] in {"", "的", "吗", "呢"} and text[current.start:a] in {"", "由", "让", "将", "给"}
            ):
                extra.append(Hit(a, b, "person", "全文姓名边界", 61))
    for value, matches in completions.items():
        if len(repeated_keeps[value]) < 2:
            extra.extend(matches)
    return extra


def _model_left_boundary(text, hit):
    value = hit.value(text)
    if hit.kind == "organization" and (lead := ORG_LEAD.match(value)):
        rest = value[lead.end():]
        regional = rest.startswith("中国") or any(administrative_parts(rest))
        if (regional or ORG_AFTER_LEAD.match(text, hit.end)) and (
            organization_value(rest) or re.fullmatch(r"[一-鿿]{2,}(?:市|县|区)(?:人民)?法院", rest)
        ):
            return replace(hit, start=hit.start + lead.end())
    if hit.kind == "person" and (lead := KINSHIP_LEAD.match(value)):
        if typical_name_form(value[lead.end():]):
            return replace(hit, start=hit.start + lead.end())
    if hit.kind == "person" and value.startswith(("子", "女")) and text[hit.start-1:hit.start] in {"其", "长", "次", "之"}:
        if typical_name_form(value[1:]):
            return replace(hit, start=hit.start + 1)
    return hit


def build_plan(text: str, registry: dict, model=None, *, doc: str = "", displays=None, csv_input=False):
    stage = rules_for_model(model)
    layout = read_fields(text, stage=stage, csv_input=csv_input)
    tentative = [h for h in layout.hits if h.needs_context and model is not None]
    rules = [h for h in layout.hits if h.kind != "signature"
             and (not h.needs_context or model is None and h.kind != "organization")]
    rules.extend(street_addresses(text, stage=stage) + answer_names(text, layout))
    # Speaker prefixes cannot act as form labels for the message that follows.
    narrative = list(text)
    for message, (a, _) in layout.speakers.items():
        narrative[a:message] = " " * (message - a)
    language = (language_rules("".join(narrative)) + names_in_statements(text)
                if stage < QwenRules.BOUNDARIES else [])
    if layout.csv_rows:
        rules = [h for h in rules if h.kind == "keep" or layout.within_csv_cell(h.start, h.end)]
    predicted = model.scan(text, layout.free, rules) if model else []
    model_keeps = sorted((h for h in predicted if h.reason == "Qwen保留"), key=lambda h: (h.start, h.end))
    if model_keeps:
        predicted = [h for h in predicted if h.reason != "Qwen保留"]
    if stage >= QwenRules.ORGANIZATION_SENTENCES:
        predicted = [part for hit in predicted for part in organization_sentence_hits(text, hit)]
    if stage >= QwenRules.MODEL_CONTEXT:
        predicted = [_model_left_boundary(text, h) for h in predicted]
    if stage >= QwenRules.ENGLISH_ORGANIZATIONS:
        predicted = list(complete_english_organizations(text, predicted, rules))
    named_kinds = {"person", "organization", "address"}
    known = {(h.kind, h.value(text)) for h in rules if h.kind in named_kinds and h.priority >= 95}
    known.update((r["kind"], r["value"]) for r in registry.values() if r["kind"] in named_kinds)
    known.update(("person", name) for name in displays or ())
    if tentative:
        field_spans = {(h.start, h.end) for h in tentative}
        # The upstream role heuristic can independently repeat the same guess
        # from the same label. Only the model or an actual known value confirms it.
        language = [h for h in language if not (
            (h.start, h.end) in field_spans and h.reason in {"role_anchored", "labeled_person"})]
        recognized = {(h.start, h.end, h.kind) for h in predicted}
        confirmed = [h for h in tentative if (h.start, h.end, h.kind) in recognized
                     or (h.kind, text[h.start:h.end]) in known]
        rules.extend(confirmed)
        known.update((h.kind, text[h.start:h.end]) for h in confirmed)
    boundaries = location_boundaries(text, predicted, language, rules, stage=stage)
    boundaries.extend(complete_phrases(text, predicted, rules, boundaries, language, stage=stage))
    if stage >= QwenRules.ORGANIZATIONS:
        boundaries.extend(organization_boundaries(text, predicted))
    for passage in layout.free:
        value = passage.value(text)
        for start, end in prose_rooms(value):
            boundaries.append(passage.project(start, end, "address", "正文楼室结构",
                                               58 if stage >= QwenRules.BOUNDARIES else 65))
        for start, end in local_rooms(value, stage=stage):
            # A repeated room is also a suffix of a complete residence. Keep
            # an existing full address and use the room to fill uncovered text.
            boundaries.append(passage.project(start, end, "address", "正文独立室号", 59))
        for site in SITE_PARKING.finditer(value):
            if not SITE_ACTION.search(site["site"]):
                boundaries.append(passage.project(*site.span("site"), "address", "具名场所内的停车位置", 88))
    for reply in layout.court_replies:
        value = reply.value(text)
        if not re.search(r"(?:出生|民族|[一-鿿]{1,4}族|职务)", value):
            continue
        for field in re.finditer(r"[^，,。；;]+", value):
            name = field[0].strip()
            if WORK_UNIT.fullmatch(name):
                start = field.start() + len(field[0]) - len(field[0].lstrip())
                boundaries.append(reply.project(start, start + len(name), "organization", "身份陈述中的工作单位", 92))
    person_ends = {h.start: h.end for h in predicted if h.kind == "person"}
    for slot in layout.hits:
        if slot.kind != "signature":
            continue
        raw = text[slot.start:slot.end]
        if ("person", raw) in known:
            rules.append(Hit(slot.start, slot.end, "person", "签名栏已登记姓名", 100))
        elif slot.end < person_ends.get(slot.start, 0) <= (slot.value_limit or slot.end):
            rules.append(Hit(slot.start, slot.end, "person", "模型人名截至签署动作", 61))
        elif model is None and typical_name_form(raw):
            rules.append(Hit(slot.start, slot.end, "person", "纯规则签名", 58))
    # A role-anchored heuristic sometimes absorbs the reporting verb. A name
    # with the same start and an independently identified end supplies the cut.
    for i, h in enumerate(language):
        stop = person_ends.get(h.start)
        if h.kind == "person" and stop and stop < h.end and text[stop:h.end] in {"说", "称", "表示"}:
            language[i] = Hit(h.start, stop, h.kind, h.reason, h.priority)
    registered_orgs = {item["value"] for item in registry.values() if item["kind"] == "organization"}
    def eligible(items):
        if layout.csv_rows:
            items = (h for h in items if h.kind == "keep" or layout.within_csv_cell(h.start, h.end))
        return eligible_names(text, items, predicted, registered_orgs, stage=stage)

    candidates = list(eligible(rules + language + predicted + boundaries))
    if stage >= QwenRules.BOUNDARY_RECOVERY:
        candidates.extend(eligible([*named_local_units(text), *listed_buildings(text)]))
        if stage >= QwenRules.ADDRESS_AND_OFFICE_FIELDS:
            candidates.extend(eligible(market_office_hits(text)))
        consolidated = stage >= QwenRules.CONSOLIDATED_BOUNDARIES
        candidates.extend(list(boundary_extensions(text, candidates,
                                                  address_fields=stage >= QwenRules.ADDRESS_AND_OFFICE_FIELDS,
                                                  organizations_only=consolidated)))
        if stage >= QwenRules.ADDRESS_AND_PROSE_BOUNDARIES:
            candidates.extend(complete_address_hits(text, candidates, include_same_start=consolidated))
    if stage >= QwenRules.MODEL_ADDRESS_STRUCTURE:
        candidates.extend(eligible(model_address_structure(text, tuple(candidates))))
    if stage >= QwenRules.MASKED_BUILDING_PREFIX:
        candidates.extend(eligible(masked_building_prefixes(text, predicted)))
    hits = choose(candidates)
    completion = (document_occurrences(text, hits, layout) if stage == QwenRules.LEGACY else
                  document_occurrences(text, hits, layout, stage=stage, predicted=predicted, rules=rules, model_keeps=model_keeps))
    additions = list(eligible(completion))
    if additions:
        candidates.extend(additions)
        hits = choose(candidates)
    people = {h.value(text) for h in hits if h.kind == "person"}
    targets, scope, extra, mentions = definitions(text, hits, layout, stage=stage)
    aliases = list(eligible(extra))
    all_hits = choose(candidates + aliases) if aliases else hits
    if stage >= QwenRules.LOCATION_CONTEXT and may_change_locations(text):
        recovered = list(eligible(location_context_hits(text, predicted, all_hits)))
        if recovered:
            all_hits = choose(all_hits + recovered)
    if stage >= QwenRules.RESEARCH_PROJECT_LOCATION:
        recovered = list(eligible(research_project_locations(text, all_hits)))
        if recovered:
            all_hits = choose(all_hits + recovered)
    if stage >= QwenRules.HIGHWAY_CHAINAGE:
        recovered = list(eligible(highway_positions(text, predicted, all_hits)))
        if recovered:
            all_hits = choose(all_hits + recovered)
    if stage >= QwenRules.ORGANIZATION_CONTEXT and may_change_organizations(text):
        recovered = list(eligible(organization_context_hits(text, predicted, all_hits)))
        if recovered:
            all_hits = choose(all_hits + recovered)
    evidence = identity_evidence(text, all_hits, stage=stage)
    objects = Objects(registry, displays or {}, text, doc)
    direct = {(link["start"], link["end"]): link for link in mentions}
    resolved = []
    names = dict.fromkeys(objects.names)
    for hit in all_hits:
        if hit.kind == "keep":
            continue
        a, b = hit.start, hit.end
        raw = hit.value(text)
        kind = hit.kind
        target = "".join(raw.split()) if hit.reason == "裁判署名" else hit.identity_value or raw
        link = direct.get((a, b))
        if kind in {"person", "organization"}:
            if link and link["type"] != "聊天昵称":
                target = link["name"]
            elif hit.reason == "全文称呼":
                target = targets[a, b][0]
        if kind == "nickname" and hit.reason in {"发言者", "通话方"} and PERSON_VALUE.fullmatch(raw):
            if raw in names or raw in people:
                kind = "person"
        if kind == "person":
            names[target] = None
        elif kind == "nickname" and link and link["type"] in {"聊天昵称", "曾用名"}:
            names[link["name"]] = None
        resolved.append((hit, kind, target, link))

    assign_person_displays(names, objects.names, objects.used, text)
    confirmed, ambiguous = ({}, set())
    person_spans = {hit.start: (hit.start, hit.end) for hit, kind, _, _ in resolved if kind == "person"}
    if stage >= QwenRules.PERSON_IDENTITY_DISPLAYS:
        confirmed, ambiguous = _confirmed_person_displays(objects, resolved, evidence)
    decisions = {}
    for hit, kind, target, link in resolved:
        a, b = hit.start, hit.end
        raw = hit.value(text)
        reason = hit.reason
        if kind == "person":
            replacement = objects.names[target]
            identity = evidence.get((a, b))
            if not identity and link and stage >= QwenRules.PERSON_IDENTITY_DISPLAYS:
                identity = evidence.get(person_spans.get(link.get("subject_start")))
            if identity:
                replacement = confirmed.get((target, identity), replacement)
                objid = objects.get(kind, target, identity, person_display=replacement if confirmed else None)
            elif target in ambiguous:
                section = f"未确认@{a}"
                existing = objects.by_key.get((kind, target, None, f"{doc}/{section}"))
                if existing:
                    replacement = objects.records[existing]["replacement"]
                else:
                    base, index = display_base(kind, target, "人员")
                    replacement = allocate_display(base, max(index, 1), objects.used, text)
                objid = objects.get(kind, target, section=section, person_display=replacement)
                reason = "同名归属待核"
            else:
                objid = None
        else:
            section = scope(a) if kind == "nickname" else None
            if kind == "nickname" and link:
                section = f"{scope(a)}/{link['type']}/{link['name']}"
            if kind in NUMBER_KINDS and not _complete_number(kind, raw, hit.reason):
                section = f"{scope(a)}@{a}"
            if kind == "plate":
                kind = "number"
                objid = objects.get(kind, target, "plate")
            else:
                objid = objects.get(kind, target, section=section)
            replacement = objects.records[objid]["replacement"]
            if kind == "nickname" and link and link["type"] in {"聊天昵称", "曾用名"} and replacement.startswith("【昵称"):
                name = link["name"]
                subject_identity = evidence.get(person_spans.get(link.get("subject_start")))
                person = confirmed.get((name, subject_identity), objects.names[name])[1:-1]
                label = "微信昵称" if link["type"] == "聊天昵称" else "曾用名"
                replacement = f"【{person}-{label}{replacement[3:-1]}】"
                objects.records[objid]["replacement"] = replacement
        decisions[(a, b)] = {
            "start": a, "end": b, "original": raw, "type": kind,
            "reason": reason, "object": objid,
            "action": "replace",
            "replacement": replacement,
            "name": target if kind == "person" else None,
        }
        if hit.reason == "全文称呼" or link:
            decisions[a, b]["definitions"] = targets.get((a, b), (None, [a]))[1]
            decisions[a, b]["alias_display"] = replacement
    relations = list(mentions)
    for who, card in zip(all_hits, all_hits[1:]):
        if (who.start, who.end) in evidence and card.kind == "id_card":
            relations.append({"type": "证件", "subject_start": who.start, "object_start": card.start,
                              "start": who.start, "end": card.end})

    used = {row["object"] for row in decisions.values()}
    return list(decisions.values()), {key: val for key, val in objects.records.items() if key in used}, relations


def render(text: str, decisions: list[dict], *, preview: bool = False):
    chunks, log = [], []
    cursor = output_pos = 0
    edits = []
    for row in decisions:
        if row.get("parts"):
            raise ValueError("旧复核记录含不连续区间，请重新准备材料后导出。")
        a, b = row["start"], row["end"]
        if not (0 <= a < b <= len(text)) or row["original"] != text[a:b]:
            raise ValueError(f"复核区间越界或原值不符：{a}–{b}")
        action = row["action"]
        if action not in {"replace", "keep", "review"}:
            raise ValueError(f"未知复核决定：{action}")
        if action == "review" and not preview:
            raise ValueError(f"还有待核位置：{a}–{b}。请在复核 JSON 或本地页面中处理。")
        value = row.get("replacement", "")
        if action == "replace":
            if not re.fullmatch(r"【[^【】\r\n]{1,40}】", value) or value == row["original"]:
                raise ValueError(f"替换须使用有效的【代号】：{a}–{b}")
        elif action == "review":
            value = "【待核】"
        else:
            value = text[a:b]
        edits.append((a, b, value, row if action == "replace" else None))
    for a, b, value, row in sorted(edits, key=lambda edit: edit[:2]):
        if a < cursor:
            raise ValueError(f"复核区间重叠：{a}–{b}")
        chunks.extend((text[cursor:a], value))
        output_pos += a - cursor
        if row is not None:
            log.append({**row, "output_start": output_pos, "output_end": output_pos + len(value)})
        cursor, output_pos = b, output_pos + len(value)
    chunks.append(text[cursor:])
    return "".join(chunks), log


def _report(text: str, rows: list[dict], *, title: str):
    groups = defaultdict(list)
    for r in rows:
        groups[r["replacement"] or "待核"].append(r)
    result = [f"# {title}\n"]
    for token, group in groups.items():
        result.append(f"## {token}\n")
        for r in group:
            a, b = r["start"], r["end"]
            line = text.count("\n", 0, a) + 1
            state = {"replace": "替换", "keep": "保留", "review": "待核"}[r["action"]]
            result.append(f"- 第 {line} 行 · {a}–{b} · {state} · {r['original']} · {r['reason']}")
            if state == "待核":
                result.append("  " + text[max(0, a-32):b+32].replace("\r", "").replace("\n", " "))
        result.append("")
    return "\n".join(result) + "\n"


def prepare(case: Path, doc: str, text: str, model=None, *, csv_input=False):
    home = document_dir(case, doc)
    db = read_registry(case)
    stage = rules_for_model(model)
    rows, objects, relationships = build_plan(text, db["objects"], model, doc=doc, displays=db.get("person_displays"),
                                             csv_input=csv_input)
    rendered, _ = render(text, rows, preview=True)
    family = "Qwen" if stage else "Otter"
    plan = {"revision": db["revision"], "model": f"{family} ({model.device})" if model else "仅规则",
            "decisions": rows, "objects": objects, "relations": relationships}
    if stage or csv_input:
        plan.update(rules_stage=int(stage), csv_input=csv_input)
    write_text(home / "原文.txt", text)
    write_text(home / "预览.txt", rendered)
    write_json(home / "复核.json", plan)
    write_text(home / "复核表.md", _report(text, rows, title="位置复核"))
    return plan, rendered


def load_review(case: Path, doc: str):
    home = document_dir(case, doc)
    return (home / "原文.txt").read_bytes().decode("utf-8"), _read_json(home / "复核.json")


def review_decisions(text, plan, rows, *, case=None):
    """Reconcile dependent aliases against the two actual, reviewed occurrences."""
    rows = [dict(row) for row in rows]
    at = {row["start"]: row for row in rows if row["action"] == "replace"}
    links, supported = [], set()
    for link in plan["relations"]:
        subject = at.get(link.get("subject_start"))
        alias = at.get(link.get("object_start"))
        if not subject or not alias:
            continue
        if link["type"] == "证件":
            if subject["object"] and alias["type"] == "id_card":
                links.append(link)
            continue
        if not link.get("name") or (subject["original"], alias["original"]) != (link["name"], link["value"]):
            continue
        consistent = subject["replacement"] == alias["replacement"]
        if link["type"] in {"聊天昵称", "曾用名"}:
            label = "微信昵称" if link["type"] == "聊天昵称" else "曾用名"
            consistent = alias["replacement"].startswith(subject["replacement"][:-1] + "-" + label)
        if consistent:
            supported.add(link["start"])
            links.append(link)

    used = {r["replacement"] for r in rows}
    independent = {}
    detached_people = []
    for row in rows:
        evidence = row.get("definitions")
        if not evidence or supported.intersection(evidence):
            continue
        row.pop("definitions", None)
        proposed = row.pop("alias_display", None)
        row["object"] = None
        row["name"] = row["original"] if row["type"] == "person" else None
        if row["action"] != "replace" or row["replacement"] != proposed:
            continue
        if TITLE.fullmatch(row["original"]):
            row.update(action="keep", reason="称呼归属未确认")
            continue
        if row["type"] == "person":
            detached_people.append(row)
            continue
        key = (tuple(evidence), row["original"])
        if key not in independent:
            base, index = display_base(row["type"], row["original"], LABELS[row["type"]])
            independent[key] = allocate_display(base, index, used, text)
        row.update(replacement=independent[key], reason="按出现位置独立遮盖")
    if detached_people:
        registry = read_registry(case) if case is not None else {}
        objects = Objects(registry.get("objects", {}), registry.get("person_displays", {}), text, "")
        used.update(objects.used)
        detached_starts = {row["start"] for row in detached_people}
        for row in rows:
            if row["type"] == "person" and row["action"] == "replace" and row["start"] not in detached_starts:
                objects.names[row.get("name") or row["original"]] = row["replacement"]
        assign_person_displays((row["original"] for row in detached_people), objects.names, used, text)
        for row in detached_people:
            row.update(replacement=objects.names[row["original"]], reason="按出现位置独立遮盖")
    return rows, links


def _check_source_values(text, rows, *, stage=QwenRules.LEGACY, csv_input=False):
    # Read the original, independently of editable review rows and output placeholders.
    layout = read_fields(text, stage=stage, csv_input=csv_input)
    for row in rows:
        if row["action"] == "replace" and not layout.within_csv_cell(row["start"], row["end"]):
            raise ValueError("替换区间跨越 CSV 单元格。请在单个单元格内重新选择。")
    values = [h for h in choose([h for h in layout.hits if h.kind == "keep" or layout.within_csv_cell(h.start, h.end)])
              if h.kind in NUMBER_KINDS | {"case_number", "social", "email", "uscc", "plate"} and h.priority >= 86]
    ordered = sorted((row["start"], row["end"]) for row in rows)
    i = 0
    for hit in values:
        a, b, kind = hit.start, hit.end, hit.kind
        cursor = a
        while i < len(ordered) and ordered[i][1] <= cursor:
            i += 1
        j = i
        while j < len(ordered) and ordered[j][0] < b:
            lo, hi = ordered[j]
            if text[cursor:lo].strip(" \t　-－—()（）"):
                break
            cursor = max(cursor, hi)
            j += 1
        if cursor < b and text[cursor:b].strip(" \t　-－—()（）"):
            raise ValueError(f"原文 {a}–{b} 的{LABELS[kind]}仍有未处理部分。请补选范围或明确保留。")


def apply(case: Path, doc: str, submitted: list[dict] | None = None):
    home = document_dir(case, doc)
    text, plan = load_review(case, doc)
    rows, links = review_decisions(text, plan, plan["decisions"] if submitted is None else submitted, case=case)
    output, log = render(text, rows)
    _check_source_values(text, rows, stage=QwenRules(plan.get("rules_stage", 0)), csv_input=plan.get("csv_input", False))
    plan["decisions"], plan["relations"] = rows, links
    db = read_registry(case)
    if plan["revision"] != db["revision"]:
        raise ValueError("准备后案内编号已更新。请重新准备该材料，再确认后导出。")
    objects = dict(db["objects"])
    names = dict(db.get("person_displays", {}))
    proposals = plan["objects"]
    object_codes = defaultdict(set)
    name_codes = defaultdict(set)
    identity_displays = plan.get("rules_stage", 0) >= QwenRules.PERSON_IDENTITY_DISPLAYS
    for row in log:
        key = row.get("object")
        if key in proposals:
            objects.setdefault(key, proposals[key])
            if row["type"] != "person" or identity_displays:
                object_codes[key].add(row["replacement"])
        if row["type"] == "person" and not (identity_displays and key in proposals and proposals[key].get("scope")):
            name = row.get("name") or row["original"]
            name_codes[name].add(row["replacement"])
    for key, codes in object_codes.items():
        if len(codes) == 1:
            objects[key] = {**objects[key], "replacement": next(iter(codes))}
    for name, codes in name_codes.items():
        if len(codes) == 1:
            names[name] = next(iter(codes))
    exported = {row["start"]: row for row in log}
    for relation in plan["relations"]:
        for field in ("subject", "object"):
            at = relation.get(f"{field}_start")
            if at is not None:
                relation[field] = exported.get(at, {}).get("object")
    write_text(home / "预览.txt", output)
    write_text(home / "复核表.md", _report(text, plan["decisions"], title="位置复核"))
    path = case / "导出" / doc / "脱敏正文.txt"
    write_text(path, output)
    write_text(home / "映射表.md", _report(text, log, title="本地替换映射"))
    write_json(home / "替换记录.json", {"replacements": log, "relations": plan["relations"]})
    if db["objects"] != objects or db.get("person_displays", {}) != names:
        db = {"revision": db["revision"] + 1, "objects": objects, "person_displays": names}
        write_json(_registry_path(case), db)
    plan["revision"] = db["revision"]
    selected_ids = {row["object"] for row in log}
    plan["objects"] = {key: obj for key, obj in objects.items() if key in selected_ids}
    write_json(home / "复核.json", plan)
    return path, output, log


def residual(text: str, log: list[dict]):
    """Find direct identifiers left after applying the same field boundaries."""
    from .case_fields import STRUCTURAL

    return [h for h in choose(read_fields(text).hits)
            if (h.kind == "uscc" or h.kind in STRUCTURAL.values()) and h.priority >= 86
            and not any(h.start < r["output_end"] and r["output_start"] < h.end for r in log)]
