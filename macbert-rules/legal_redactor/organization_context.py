"""Recognize visible organizations and enforce their local boundaries."""

import re
from dataclasses import replace

from .case_context import MASKED_MARK
from .case_fields import ENGLISH_ORG, Hit, organization_value, typical_name_form
from .case_phrases import police_end, territorial_prefixes
from .case_profile import PROCEDURAL_ROLE, QWEN_REASONS


PUBLIC_UNIT = re.compile(r"(?P<police>公安(?:分)?局)|法律援助(?:局|中心)")
CLAUSE_BREAK = re.compile(
    r"依法|要求|委托|通知|责令|下设|设有|联合|会同|指定|下辖|管辖|派驻|联系|指导|协调|决定|同意"
    r"|或|以及|及各|及其|下属"
)
QUOTED_TITLE = re.compile(r"《[^》\r\n]*》")
PAYMENT_PARTY = re.compile(
    r"(?:法院|人民法院)判决(?P<name>[一-鿿]{2,12}?)向(?:原告|债权人|申请人)支付货款"
)
APPEAL_PARTY = re.compile(
    r"(?:破产)?管理人(?:已|受托)?代表(?P<name>[一-鿿]{2,12}?)向[一-鿿]{2,24}?法院提起上诉"
)
GENERIC_BUSINESS = re.compile(r"(?:公司|该公司|企业|当事人|债务人|被告|珠宝|商品)|[某该这那其].*")
SENTENCE_END = re.compile(r"[。！？]")
PARENTHESIS_END = {"（": "）", "(": ")"}
PROVINCIAL_DEPARTMENT = re.compile(r"[一-鿿]{2,14}厅")
LATIN_WORD_PREFIX = re.compile(r"[A-Za-z]{1,39}\Z")
LATIN_IDENTIFIER_EDGE = re.compile(r"[A-Za-z0-9_@./%+'-]")
LATIN_WORD_CHAR = re.compile(r"[A-Za-z0-9_]")
ENGLISH_COMPANY_BODY = (
    r"[A-Z][A-Za-z]{1,39}(?:[ \t]+[A-Z][A-Za-z]{0,39}){0,7}[ \t]+(?i:Limited|Ltd\.?|Inc\.?|LLC)"
)
DOTTED_INITIALS = r"(?:[A-Z]\.){2,5}[ \t]+"
ENGLISH_COMPANY = re.compile(ENGLISH_COMPANY_BODY)
INITIALLED_COMPANY = re.compile(DOTTED_INITIALS + ENGLISH_COMPANY_BODY)
INITIALS_BEFORE_WORD = re.compile(r"(?<![A-Za-z0-9_@./%+'-])" + DOTTED_INITIALS + r"\Z")
COMPANY_ROLE_FIELD = re.compile(
    rf"(?:^|[\r\n。！？；;，,])[ \t　]*{PROCEDURAL_ROLE.pattern}[ \t　]*[:：]?[ \t　]*[“「\"]?[ \t　]*\Z"
)


def complete_english_organizations(text, predicted, rules):
    """Repair a clipped company word and join dotted initials with local evidence."""
    confirmed = predicted + [h for h in rules if h.priority >= 95]
    known = {h.value(text) for h in confirmed
             if h.kind == "organization" and INITIALLED_COMPANY.fullmatch(h.value(text))}
    protected = [h for h in (*rules, *predicted) if h.kind != "organization"]
    for hit in predicted:
        if hit.kind != "organization" or hit.reason not in QWEN_REASONS:
            yield hit
            continue
        prefix = LATIN_WORD_PREFIX.search(text, max(0, hit.start - 40), hit.start)
        start = prefix.start() if prefix else hit.start
        if (not ENGLISH_COMPANY.fullmatch(text, start, hit.end)
                or start and LATIN_IDENTIFIER_EDGE.match(text, start - 1)
                or MASKED_MARK.search(text, start, hit.end)
                or LATIN_WORD_CHAR.match(text, hit.end)):
            yield hit
            continue
        blocked_until = max((h.end for h in protected if h.start < hit.start), default=0)
        if start < hit.start and start < blocked_until:
            yield hit
            continue
        initials = INITIALS_BEFORE_WORD.search(text, max(0, start - 32), start)
        if initials:
            left = initials.start()
            if left >= blocked_until and (text[left:hit.end] in known
                                          or COMPANY_ROLE_FIELD.search(text, max(0, left - 40), left)):
                start = left
        yield replace(hit, start=start) if start != hit.start else hit


def _complete_organization(name, core):
    return (
        organization_value(name) or organization_value(core) or ENGLISH_ORG.search(core)
        or any(span == (0, len(core)) for span in named_public_units(core))
        or core.endswith("厅") and any(
            a == 0 and core[b - 1] in "省区" and PROVINCIAL_DEPARTMENT.fullmatch(core, b)
            for a, b, _ in territorial_prefixes(core)
        )
    )


def organization_sentence_hits(text, hit):
    """Cut a Qwen organization at sentence marks outside balanced qualifiers."""
    if hit.kind != "organization" or hit.reason not in QWEN_REASONS:
        yield hit
        return
    value = hit.value(text)
    if not SENTENCE_END.search(value):
        yield hit
        return

    opens = []
    qualifiers = []
    for i, char in enumerate(value):
        if char in PARENTHESIS_END:
            opens.append((i, PARENTHESIS_END[char]))
        elif opens and char == opens[-1][1]:
            start, _ = opens.pop()
            qualifiers.append((start, i))
    cuts = [m.start() for m in SENTENCE_END.finditer(value)
            if not any(a < m.start() < b for a, b in qualifiers)]
    if not cuts:
        yield hit
        return
    # Validate the name around any qualifier, while retaining the original
    # qualifier in the returned span and preserving source offsets.
    name_chars = list(value)
    for a, b in qualifiers:
        name_chars[a:b + 1] = [""] * (b + 1 - a)
    start = 0
    for stop in (*cuts, len(value)):
        item = value[start:stop]
        name = item.strip()
        core = "".join(name_chars[start:stop]).strip()
        if _complete_organization(name, core):
            a = hit.start + start + len(item) - len(item.lstrip())
            yield replace(hit, start=a, end=a + len(name))
        start = stop + 1


def named_public_units(text):
    if not PUBLIC_UNIT.search(text):
        return
    titles = [m.span() for m in QUOTED_TITLE.finditer(text)]
    for start, area_end, _ in territorial_prefixes(text):
        root = PUBLIC_UNIT.match(text, area_end)
        if not root:
            continue
        end = police_end(text, root.end()) if root["police"] else root.end()
        if root["police"] and (end == root.end() or CLAUSE_BREAK.search(text, root.end(), end)):
            continue
        if not MASKED_MARK.search(text[start:end]) and not any(a <= start and end <= b for a, b in titles):
            yield start, end


def may_change_organizations(text):
    return (next(named_public_units(text), None) is not None
            or bool(PAYMENT_PARTY.search(text) and APPEAL_PARTY.search(text)))


def organization_context_hits(text, predicted, selected):
    for a, b in named_public_units(text):
        if not any(h.start < b and a < h.end and (
            h.kind not in {"organization", "address"}
            or h.priority >= 61 or h.start < a or b < h.end
            or (h.start, h.end, h.kind) == (a, b, "organization")
        ) for h in selected):
            yield Hit(a, b, "organization", "属地与具名机关部件组装", 61)

    payments = list(PAYMENT_PARTY.finditer(text))
    appeals = list(APPEAL_PARTY.finditer(text))
    corroborated = {m["name"] for m in payments} & {m["name"] for m in appeals}
    for match in (*payments, *appeals):
        name = match["name"]
        if (name not in corroborated or GENERIC_BUSINESS.fullmatch(name) or MASKED_MARK.search(name)
                or typical_name_form(name)
                or any(h.kind == "person" and h.value(text) == name for h in (*predicted, *selected))):
            continue
        a, b = match.span("name")
        if not any(h.start < b and a < h.end for h in selected):
            yield Hit(a, b, "organization", "货款判决与管理人上诉共同指向", 61)
