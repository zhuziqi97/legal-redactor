"""Resolve explicit definitions and identity evidence before assigning case aliases."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from itertools import accumulate
import re

from .allowlist import is_statute_title
from .case_phrases import MOTION, common_places, regional_branch_end
from .case_organizations import BRANCH_TYPE, GENERIC_OFFICE, NUMBERED_TYPE, PUBLIC_FORMS, independent_forms, within_public_form
from .case_fields import (
    EMPTY, ORG, ORG_TYPE, REFERENCE_LEAD, Hit, NAME, PERSON_VALUE, ROLE, TITLE, TURN, WIDTH,
    organization_value, typical_name_form,
)
from .patterns import _id18_checksum_ok
from .case_profile import PROCEDURAL_ROLE, QWEN_REASONS, QwenRules, is_model_hit
from .suspects import has_surname

ALIAS_SUFFIX = re.compile(r"[（(]\s*(?:以下)?简称[：:]?\s*([^）)\r\n]{2,30})[）)]")
PERSON_ALIAS = re.compile(
    r"([\u3400-\u9fff](?:总|经理|主任|老师|师傅|老板|律师))"
    r"\s*(?:就是|是)\s*(?:项目负责人|公司负责人|负责人|经办人)?"
)
FORMER_NAME = re.compile(r"(?:曾用名|原名|以前叫|绰号|外号|小名|网名|(?:微信|聊天)?昵称|显示名|备注名)(?:叫|为|是|[：:])?")
ALIAS_VALUE = re.compile(r'[“"「]([^，。；！？\r\n”"」]{1,24})[”"」]|([\w·・-]{2,12})')
STATEMENT_FOLLOWUP = re.compile(
    r"\s*(?:(?:(?:这|该|此|上述)(?:一|个|种)?)?(?:说法|陈述|结论)"
    r"|(?:并)?不属实|有待核实|尚未证实|无法确认"
    r"|(?:更正|纠正)(?=\s*[：:，,。]|\s*$)"
    r"|(?:刚才|前面|此前|上述)(?:的?(?:说法|陈述|内容))?(?:有误|说错了|不准确))"
)
UNCERTAIN_ASSERTION = re.compile(r"或者|或是|抑或|还是|(?:^|[，,：:\s])或|[记说]不[清准]|不(?:确定|清楚|知道|记得)|拿不准|可能")
FOLLOWUP_CHOICE = re.compile(r"[ \t]*(?:或者|或是|抑或|还是)")
CLAUSE = re.compile(r"[^，,。；;！!？?\r\n]+[。！？!?；;]?")
NEGATED = re.compile(r"不是|并非|没有|从未|不认识|未使用|否认|没用|不知道|不清楚")
NON_ASSERTION = re.compile(r"不是|并非|否认|是否|是不是|会不会|可能|假如|假设|如果|怀疑|谁|什么|[吗么呢](?=[，,。！？!?；;]|$)")
SENTENCE = re.compile(r"[^。！？!?；;\r\n]+[。！？!?；;]?")
WEAK_TITLE = re.compile(r"[\u3400-\u9fff](?:总|经理|主任|老师|师傅|老板|律师)")
TITLE_ORG = re.compile(rf"(?P<unit>[\u3400-\u9fffA-Za-z0-9]{{1,24}}(?:{ORG}))的?$")
LABEL_BEFORE_ID = re.compile(r"^[\s，,；;|｜]*(?:(?:公民身份号码|身份证号码?|证件号码?)\s*[：:]\s*)?$")
PERSON_ROLE_BEFORE_ID = re.compile(
    r"(?:^|[\r\n。；;])[ \t　]*(?:原告|被告人?|申请人|被申请人|第三人)[ \t　]*[：:][ \t　]*$"
)
ANONYMOUS_NAME = re.compile(r"[\u3400-\u9fff]{0,2}\s*(?:某+|[Xx＊*×]{1,4})(?:\s*[\u3400-\u9fff0-9]){0,2}")
MASKED_MARK = re.compile(r"某{2,}|(?<=[\u3400-\u9fff])某(?=[甲乙丙丁\u3400-\u9fff]|$)|[＊*×]+|[Xx]{2,}|(?<![A-Za-z])(?:X|x)(?=[\u3400-\u9fff]|$)")
COURTESY_NAME = re.compile(r"[\u3400-\u9fff]{1,2}(?:先生|女士|小姐)")
ROLE_VALUE = re.compile(r"(?:[：:]|[ \t]{2,})[ \t]*$")
IDENTITY_DETAILS = re.compile(r"[，,]\s*(?:男|女|[0-9]{2}岁|汉族|住址|住在|身份证|出生|系)")
CITATION = re.compile(r"《[^》\r\n]+》")
CITATION_VERB = r"依照|根据|参照|依据|按照"
CITATION_INTRO = re.compile(rf"(?:{CITATION_VERB})\s*$")
ISSUED_TITLE = re.compile(r"《(?P<issuer>[^《》]{1,30}?(?:政府|委员会|法院|检察院|部|厅|局|办公室))关于[^《》]+的(?:通知|公告|通告)》")
QWEN_ISSUED_TITLE = re.compile(
    r"《(?P<issuer>[^《》，。]{1,30}?(?:政府|委员会|法院|检察院|部|厅|局|办公室))"
    r"[^《》]*(?:告知书|决定书|答复书|批复|意见书|实施方案|办法|规定)》"
)
# A jurisdiction and year are part of a cited annual standard's title.
# Require a citation lead or continuation and the complete title shape.
ANNUAL_STANDARD_TITLE = (
    r"[\u3400-\u9fff]{2,12}?(?:省|自治区|市)[ \t]*"
    r"[12][0-9]{3}[ \t]*年度?[ \t]*[\u3400-\u9fff]{2,32}?标准"
)
ANNUAL_STANDARD = re.compile(
    rf"(?:{CITATION_VERB}|适用|执行|以及|[和与及])[ \t]*(?P<title>{ANNUAL_STANDARD_TITLE})"
)
MASKED_LOCATION_TAIL = re.compile(r"(?:某+|[Xx＊*×]+)(?:街道|镇|乡|村|路|街|巷|(?:精)?鉴字|(?:路)?口|号|楼|区|县)(?:[Xx＊*×]+)?")
MASKED_BRANCH = re.compile(rf"(?:某+|[×＊*Xx]+){BRANCH_TYPE}")
PLATE_LABEL = re.compile(r"车牌(?:号码?)?[为是：: ]*$")
MASKED_PLATE = re.compile(r"[一-鿿][A-ZＡ-Ｚ][A-ZＡ-Ｚ0-9０-９×＊*]{4,7}")
MASKED_OFFICE_TAIL = re.compile(rf"(?:某+|[×＊*Xx]+)(?:局|委员会|人民政府|办公室|分局|{NUMBERED_TYPE}|高中|初中)")
ANONYMOUS_ORG_START = re.compile(r"(?:^|[，,。；;：:\n]|申请人|原告|被告)[ \t]*(?:某+|[×＊*]+)$")
LAND_USE = re.compile(r"(?:菜地|耕地|林地|宅基地)(?:上|里)?")
PLACE_TYPE = re.compile(r"住处|家中|村里|小区|路口|店里|教室|大厅|停车场|停车库|车库")
FACILITY_NAME = re.compile(r"(?:医院|大学|小学|中学|学院|法院|检察院|银行|支行|有限公司)$")
PUBLISHED_UNIT = re.compile(r"(?<![A-Za-zＡ-Ｚａ-ｚ0-9])([A-ZＡ-Ｚ])(?:银行|医院|学校|"
                            r"(?:融资担保|担保|保险|物业|物流)?(?:股份有限公司|有限责任公司|有限公司|公司))")
MASKED_BANK = re.compile(r"(?:某+|[＊*×]+)银行")


def published_branches_and_aliases(text):
    """Only a written definition establishes a letter as the party's placeholder."""
    names = set()
    for party in PUBLISHED_UNIT.finditer(text):
        end = regional_branch_end(text, party.start(), party.end())
        alias = ALIAS_SUFFIX.match(text, end)
        if alias:
            short = alias[1].strip().strip('“”「」"')
            if short.startswith(party[1]) and PUBLISHED_UNIT.fullmatch(short):
                names.update((text[party.start():end], short))
    for _, start, end in _all_spans(text, names):
        if not start or not re.fullmatch(r"[A-Za-zＡ-Ｚａ-ｚ0-9]", text[start-1]):
            yield start, end
    for parent in MASKED_BANK.finditer(text):
        end = regional_branch_end(text, parent.start(), parent.end())
        if end > parent.end():
            yield parent.start(), end


def eligible_names(text, candidates, predicted, registered_orgs=(), *, stage=QwenRules.LEGACY):
    """Apply the same meaning and boundary tests to proposals from either source."""
    public = independent_forms(text)
    public_starts = list(public)
    accepted_model = {(h.start, h.end, h.kind) for h in predicted}
    citations = []
    model_ends = {h.end: h for h in predicted if h.kind == "organization"}
    for title in CITATION.finditer(text):
        if (is_statute_title(title[0], following=text[title.end():title.end()+15])
                or re.fullmatch(ANNUAL_STANDARD_TITLE, title[0][1:-1])):
            start = title.start()
            hit = model_ends.get(start)
            if hit and CITATION_INTRO.search(text[max(0, hit.start-8):hit.start]):
                start = hit.start
            citations.append((start, title.end()))
        elif CITATION_INTRO.search(text[max(0, title.start()-8):title.start()]):
            notice = ISSUED_TITLE.fullmatch(title[0])
            if notice:
                # An administrative notice may name a private party in its subject.
                citations.append((title.start(), title.start() + notice.end("issuer")))
        if stage >= QwenRules.BOUNDARIES and (notice := QWEN_ISSUED_TITLE.fullmatch(title[0])):
            citations.append((title.start(), title.start() + notice.end("issuer")))
    citations.extend(match.span("title") for match in ANNUAL_STANDARD.finditer(text))
    citations.sort()
    citation_starts = [a for a, _ in citations]
    citation_ends = list(accumulate((b for _, b in citations), max))
    masked_orgs = [(h.start, h.end) for h in predicted
                   if h.kind == "organization" and MASKED_MARK.search(h.value(text))]
    # A published anonymous company and its named branch form one mention.
    # Preserve exact repetitions even when the model detects the parent only once.
    branches = set()
    for start, end in masked_orgs:
        full_end = regional_branch_end(text, start, end)
        if full_end > end:
            branches.add(text[start:full_end])
    masked_orgs.extend((a, b) for _, a, b in _all_spans(text, branches))
    masked_orgs.extend(published_branches_and_aliases(text))
    masked_orgs.sort()
    masked_starts = [a for a, _ in masked_orgs]
    masked_ends = list(accumulate((b for _, b in masked_orgs), max))
    for hit in candidates:
        if hit.kind not in {"person", "organization", "address", "nickname"}:
            yield hit
            continue
        a, b = hit.start, hit.end
        value = hit.value(text)
        if stage >= QwenRules.OCCURRENCES and PROCEDURAL_ROLE.fullmatch(value):
            continue
        if (hit.reason not in {"全文称呼", "机构简称"} and not (hit.kind == "organization" and value in registered_orgs) and
                (within_public_form(a, b, public, public_starts) or GENERIC_OFFICE.fullmatch(value))):
            continue
        if (hit.kind in {"organization", "address"} and is_model_hit(hit, stage)
                and value not in registered_orgs and value in common_places()
                and MOTION.search(text[max(0, a-4):a])):
            continue
        if (hit.kind == "person" and PLATE_LABEL.search(text[max(0, a-10):a])
                and MASKED_PLATE.fullmatch(value) and MASKED_MARK.search(value)):
            continue
        if (hit.kind == "organization" and MASKED_BRANCH.match(text, b)
                and value.removesuffix("股份有限公司") in PUBLIC_FORMS):
            continue
        if hit.kind in {"person", "nickname"} and (
                ANONYMOUS_NAME.fullmatch(value) or COURTESY_NAME.fullmatch(value)):
            continue
        masked = bisect_right(masked_starts, a) - 1
        if hit.kind in {"organization", "address"} and (
                masked >= 0 and b <= masked_ends[masked]
                or hit.kind == "organization" and MASKED_MARK.search(value)
                or hit.kind == "organization" and a and text[a-1] in "某×＊*"
                and ANONYMOUS_ORG_START.search(text[max(0, a-16):a])
                or hit.kind == "address" and (
                    MASKED_LOCATION_TAIL.match(text, b) and hit.reason not in {"住所中的已知地域", "遮名道路中的地域"}
                    and not (stage >= QwenRules.MASKED_ADDRESSES and hit.reason in QWEN_REASONS
                             and not MASKED_MARK.search(value))
                    or MASKED_OFFICE_TAIL.match(text, b)
                    or MASKED_MARK.search(value) and not re.search(r"\d+(?:号|室|栋)", value))):
            continue
        i = bisect_right(citation_starts, a) - 1
        if i >= 0 and b <= citation_ends[i] and hit.kind in {"organization", "address"}:
            continue
        if hit.kind in {"organization", "address"} and (
                ORG_TYPE.fullmatch(value) or REFERENCE_LEAD.match(value) or PLACE_TYPE.fullmatch(value)
                or hit.kind == "address" and LAND_USE.fullmatch(value)):
            continue
        if hit.reason == "org_suffix" and not (
                organization_value(value) and re.search(r"(?:有限公司|有限责任公司|合伙企业(?:[（(][^）)]+[）)])?)$", value)
                or (a, b, hit.kind) in accepted_model):
            continue
        if hit.reason == "role_anchored" and not (
                (a, b, hit.kind) in accepted_model
                or typical_name_form(value) and (ROLE_VALUE.search(text[max(0, a-6):a])
                                                 or IDENTITY_DETAILS.match(text, b))):
            continue
        if (hit.kind == "address" and is_model_hit(hit, stage) and FACILITY_NAME.search(value)
                and organization_value(value)):
            hit = Hit(a, b, "organization", "具名机构用作地点", hit.priority)
        yield hit


def choose(hits: list[Hit]) -> list[Hit]:
    positions: list[int] = []
    ends: list[int] = []
    chosen: list[Hit] = []
    for hit in sorted(hits, key=lambda h: (-h.priority, h.start, h.start - h.end)):
        i = bisect_right(positions, hit.start)
        if (i and ends[i - 1] > hit.start) or (i < len(positions) and positions[i] < hit.end):
            continue
        positions.insert(i, hit.start)
        ends.insert(i, hit.end)
        chosen.append(hit)
    return sorted(chosen, key=lambda h: h.start)


def _all_spans(text: str, values):
    values = sorted(set(values) - {""}, key=len, reverse=True)
    if values:
        for m in re.finditer("|".join(map(re.escape, values)), text):
            raw = m[0]
            if raw.isascii() and ((m.start() and text[m.start()-1].isascii() and text[m.start()-1].isalnum())
                                  or (m.end() < len(text) and text[m.end()].isascii() and text[m.end()].isalnum())):
                continue
            yield raw, m.start(), m.end()


def _qualifies_previous(text, start=0):
    return STATEMENT_FOLLOWUP.match(text, start) or FOLLOWUP_CHOICE.match(text, start)


def affirmative(text):
    turn = TURN.match(text)
    return not ((turn and turn[1].startswith("问"))
                or text.rstrip().endswith(("？", "?")) or NON_ASSERTION.search(text))


REPORTED = re.compile(r"转述|听说|据说|听.{1,8}说|猜测|推测")
DISPUTED = re.compile(r"(?:否认|质疑|更正|撤回|推翻).{0,6}(?:这|该|上述|此前)(?:种|一|个)?(?:说法|陈述|认定)")
TOPIC = re.compile(r"(?:昵称|网名|别称|曾用名|原名|称呼|身份|号码|登记|使用|地址|金额)")
SHORT_REPLY = re.compile(r'[ \t]*(?:我是|我叫|是|叫)?[“"「]?([\u3400-\u9fff·]{2,4})[”"」]?[。！! \t]*')
SHORT_CORRECTION = re.compile(r"(?:其实|实际)是[ \t]*")
QUESTION_ACTION = re.compile(r"谁([\u3400-\u9fff]{1,3}?)(?:了|过|的)")


def answer_names(text, layout):
    hits = []
    for question, answer in layout.answers:
        q = text[slice(*question)]
        if not re.search("谁|姓名|名字|叫什么", q) or FORMER_NAME.search(q):
            continue
        reply = None
        action = QUESTION_ACTION.search(q)
        if action:
            # In a short answer the verb reused from the question is outside the name.
            reply = re.compile(rf"[ \t]*(?:是)?({PERSON_VALUE.pattern})"
                               rf"{re.escape(action[1])}的[。！! \t]*").fullmatch(text, *answer)
        reply = reply or SHORT_REPLY.fullmatch(text, *answer)
        if reply and PERSON_VALUE.fullmatch(reply[1]) and has_surname(reply[1]) and not (
                TITLE.fullmatch(reply[1]) or ROLE.fullmatch(reply[1]) or NON_ASSERTION.search(reply[1])
                or UNCERTAIN_ASSERTION.search(reply[1])):
            hits.append(Hit(*reply.span(1), "person", "姓名短答", 65))
    return hits


def disputed(text, start, end, question, answer_end):
    """A qualification withdraws the claim it refers to, within this statement."""
    body = text[start:end]
    if REPORTED.search(body) or NON_ASSERTION.search(body) or UNCERTAIN_ASSERTION.search(body):
        return True
    topic = TOPIC.findall(body)
    if FORMER_NAME.search(body) or PERSON_ALIAS.search(body):
        topic.append("称呼")
    if not topic:
        topic = TOPIC.findall(question)
    for clause in CLAUSE.finditer(text, end, answer_end):
        rest = clause[0].strip()
        if not rest:
            continue
        topics = TOPIC.findall(rest)
        if topics and not set(topics).intersection(topic) and not PERSON_ALIAS.search(rest):
            # A correction explicitly limited to another item leaves this claim intact.
            continue
        if (_qualifies_previous(rest) or DISPUTED.search(rest) or UNCERTAIN_ASSERTION.search(rest)
                or re.search("有误|需核实|待核实|说错", rest)):
            return True
        correction = SHORT_CORRECTION.match(rest) if not topics else None
        if correction and SHORT_REPLY.fullmatch(rest, correction.end()):
            return True
    return False


def definitions(text, chosen, layout, *, stage=QwenRules.LEGACY):
    sections = sorted(set(layout.sections))
    scope = lambda i: bisect_right(sections, i)
    by_start = {h.start: h for h in chosen}
    people = {text[h.start:h.end] for h in chosen if h.kind == "person"}
    by_end = {h.end: h for h in chosen if h.kind in {"person", "organization"}}
    positions = [h.start for h in chosen]
    answer_blocks = layout.answers
    answer_starts = [start for _, (start, _) in answer_blocks]
    registrations = [h for h in chosen if h.kind == "person" and h.reason in {"被询问人", "被讯问人"}]
    registration_starts = [h.start for h in registrations]
    speaker_starts = sorted(layout.speakers)
    bindings = defaultdict(dict)
    objections = set()
    attributed = {}
    for h in chosen:
        if h.kind == "person" and re.match(r"(?:称|说|表示|陈述)[，,：:“]?", text[h.end:h.end+5]):
            sentence = SENTENCE.match(text, h.end)
            if sentence:
                attributed[h.end] = (sentence.end(), text[h.start:h.end])
    attributed_starts = sorted(attributed)
    extra, links = [], []

    def chat_speaker(at):
        i = bisect_right(speaker_starts, at) - 1
        if i >= 0:
            start = speaker_starts[i]
            if scope(start) == scope(at) and "\n" not in text[start:at]:
                return layout.speakers[start]
        return None

    def source(at):
        speaker = chat_speaker(at)
        if speaker:
            return text[slice(*speaker)]
        i = bisect_right(attributed_starts, at) - 1
        if i >= 0:
            end, who = attributed[attributed_starts[i]]
            if at < end:
                return who
        return None

    def interviewee(at):
        i = bisect_right(registration_starts, at) - 1
        if i >= 0 and scope(registration_starts[i]) == scope(at):
            return registrations[i]
        speaker = chat_speaker(at)
        if speaker:
            name = text[slice(*speaker)]
            if name in people:
                return Hit(*speaker, "person", "发言者", 100)
        return None

    def title_organization(at):
        i = bisect_left(positions, at) - 1
        if i >= 0:
            candidate = chosen[i]
            if candidate.kind == "organization" and text[candidate.end:at] in {"", "的"}:
                return text[candidate.start:candidate.end]
        prefix = re.split(r"[，,。；;：:\r\n]", text[max(0, at-36):at])[-1]
        match = TITLE_ORG.search(prefix)
        return match["unit"] if match else None

    def bind(a, b, target, relation, statement, question=None):
        raw, full = text[a:b], text[target.start:target.end]
        if raw == full or raw in EMPTY or NON_ASSERTION.search(raw) or UNCERTAIN_ASSERTION.search(raw):
            return
        unit = title_organization(a) if WEAK_TITLE.fullmatch(raw) else None
        bindings[scope(a), raw, unit, source(a)].setdefault(full, []).append((a, target.kind))
        kind = "nickname" if relation in {"聊天昵称", "曾用名"} else target.kind
        extra.append(Hit(a, b, kind, relation, 104 if kind == "nickname" else 101))
        link = {"type": relation, "name": full, "value": raw, "start": a, "end": b,
                "subject_start": target.start, "object_start": a,
                "statement_start": statement[0], "statement_end": statement[1],
                "scope": scope(a), "source": source(a)}
        if question:
            link["question_start"], link["question_end"] = question
        links.append(link)

    for sentence in SENTENCE.finditer(text):
        body = sentence[0]
        if not (ALIAS_SUFFIX.search(body) or FORMER_NAME.search(body) or PERSON_ALIAS.search(body)):
            continue
        if body.endswith(("？", "?")):
            continue
        for label in PERSON_ALIAS.finditer(body):
            if NEGATED.search(body[:label.start()]) and not affirmative(body[:label.start()]):
                a = sentence.start() + label.start(1)
                target = by_start.get(sentence.start() + label.end())
                if target:
                    objections.add((scope(a), label[1], title_organization(a), text[target.start:target.end]))
        i = bisect_right(answer_starts, sentence.end() - 1) - 1
        qa = answer_blocks[i] if i >= 0 and sentence.start() < answer_blocks[i][1][1] else None
        after = SENTENCE.search(text, sentence.end())
        limit = qa[1][1] if qa else sentence.end()
        if after and scope(after.start()) == scope(sentence.start()) and (
                DISPUTED.search(after[0]) or _qualifies_previous(after[0])):
            limit = max(limit, after.end())
        clauses = re.finditer(r"[^，,]+", sentence[0])
        for clause in clauses:
            base = sentence.start() + clause.start()
            lead = text[sentence.start():base]
            unresolved = (REPORTED.search(lead)
                          or source(base) is None and re.search(r"(?:说|称|认为|表示)[，,：:“]+$", lead)
                          or disputed(text, base, sentence.start() + clause.end(), text[slice(*qa[0])] if qa else "", limit))
            body = re.sub(r"^\s*(?:答话|答)\s*[：:]\s*", "", clause[0])
            start = base + len(clause[0]) - len(body)
            statement = qa[1] if qa else sentence.span()
            speaker = chat_speaker(start + len(body.rstrip(" 。！!")))
            if speaker and start <= speaker[0] and speaker[1] < start + len(body):
                cut = speaker[1] - start + 1
                start, body = start + cut, body[cut:]

            for alias in ALIAS_SUFFIX.finditer(body):
                target = by_end.get(start + len(body[:alias.start()].rstrip()))
                raw = alias[1].strip(" “”\"「」")
                if (target and raw and "《" not in raw and not unresolved
                        and not (stage >= QwenRules.OCCURRENCES and PROCEDURAL_ROLE.fullmatch(raw))):
                    a = start + alias.start(1) + alias[1].index(raw)
                    relation = "机构简称" if target.kind == "organization" else "人物简称"
                    bind(a, a + len(raw), target, relation, statement)

            for alias in PERSON_ALIAS.finditer(body):
                target = by_start.get(start + alias.end())
                if not unresolved and target and target.kind == "person" and not body[target.end-start:].strip(" 。！!"):
                    bind(start + alias.start(1), start + alias.end(1), target, "人物简称", statement)

            for intro in FORMER_NAME.finditer(body):
                cue = start + intro.start()
                previous = bisect_left(positions, cue) - 1
                target = chosen[previous] if previous >= 0 else None
                if not (target and target.kind == "person" and target.start >= start
                        and text[target.end:cue].strip() in {"", "的"}):
                    target = None
                prefix = body[:intro.start()].strip(" 的")
                i = bisect_right(answer_starts, cue) - 1
                question = answer_blocks[i][0] if i >= 0 and cue < answer_blocks[i][1][1] else None
                if target is None and prefix == "我":
                    target = interviewee(cue)
                if target is None and prefix in {"", "他", "她"} and question:
                    qlo, qhi = question
                    if FORMER_NAME.search(text, qlo, qhi):
                        people = [h for h in chosen[bisect_left(positions, qlo):bisect_left(positions, qhi)]
                                  if h.kind == "person"]
                        if len(people) == 1:
                            target = people[0]
                value = ALIAS_VALUE.fullmatch(body[intro.end():].strip().rstrip("。！!"))
                if value is None:
                    continue
                raw = value[1] or value[2]
                a = start + body.index(raw, intro.end())
                identified = by_start.get(a)
                has_boundary = (identified and identified.end == a + len(raw)
                                and identified.kind in {"person", "nickname"})
                if not (value[1] or has_boundary or prefix == "我" or intro[0].endswith(("：", ":"))):
                    continue
                if raw in EMPTY or NON_ASSERTION.search(raw) or UNCERTAIN_ASSERTION.search(raw):
                    continue
                if target is None or unresolved:
                    extra.append(Hit(a, a + len(raw), "nickname", "别称值", 66))
                    continue
                relation = ("聊天昵称" if "昵称" in intro[0] or "显示名" in intro[0] or "备注名" in intro[0]
                            else "曾用名" if intro[0].startswith(("曾用名", "原名", "以前叫")) else "人物别称")
                bind(a, a + len(raw), target, relation, statement, question)

    # A direct short reply can define the value the question asks for.
    for q, ans in answer_blocks:
        query = text[slice(*q)]
        reply = SHORT_REPLY.fullmatch(text, *ans)
        if not reply or FORMER_NAME.search(text, *ans) or disputed(text, *ans, query, ans[1]):
            continue
        title = WEAK_TITLE.search(text, *q)
        person = by_start.get(reply.start(1))
        if title and person and person.kind == "person" and person.end == reply.end(1) and re.fullmatch(
                r"(?:你们说的|你说的)?[^，。？！?]{1,8}(?:是谁|指谁|指的是谁)[？?]?", query):
            bind(*title.span(), person, "人物简称", ans, q)
        elif FORMER_NAME.search(query):
            subjects = [h for h in chosen if q[0] <= h.start < q[1] and h.kind == "person"]
            target = subjects[0] if len(subjects) == 1 else None
            if not subjects and not re.search("他|她|对方|别人", query):
                target = interviewee(ans[0])
            a, b = reply.span(1)
            if reply[1] in EMPTY or NEGATED.search(reply[1]) or UNCERTAIN_ASSERTION.search(reply[1]):
                continue
            known = by_start.get(a)
            if not (known and known.end == b or text[a-1:a] in {"“", '"', "「"}
                    or has_surname(reply[1]) or reply[1].startswith(("小", "阿", "老"))):
                continue
            kind = "聊天昵称" if "昵称" in query else "曾用名" if "以前" in query or "曾用名" in query else "人物别称"
            if target:
                bind(a, b, target, kind, ans, q)
            else:
                extra.append(Hit(a, b, "nickname", "别称短答", 66))

    rejected = set()
    for (section, raw, unit, _), names in bindings.items():
        for name, evidence in names.items():
            if len(names) > 1 or (section, raw, unit, name) in objections:
                rejected.update(at for at, _ in evidence)
    if rejected:
        links = [link for link in links if link["start"] not in rejected]
        extra = [hit for hit in extra if hit.start not in rejected]
    chat_names = defaultdict(list)
    for link in links:
        if link["type"] == "聊天昵称":
            chat_names[link["scope"], link["value"]].append(link)
    targets = {}
    bank_aliases = defaultdict(list)
    if stage >= QwenRules.RECOVERY:
        for link in links:
            if (link["type"] == "机构简称" and "银行" in link["value"]
                    and link["value"].endswith(("分行", "支行")) and source(link["start"]) is None):
                bank_aliases[link["value"]].append(link)
    for raw, a, b in _all_spans(text, (key[1] for key in bindings)):
        i = bisect_right(positions, a) - 1
        containing = chosen[i] if i >= 0 else None
        if (containing and containing.kind in {"person", "organization"}
                and containing.start <= a and b <= containing.end
                and (a, b) != (containing.start, containing.end)):
            continue
        unit = title_organization(a) if WEAK_TITLE.fullmatch(raw) else None
        same_span = by_start.get(a)
        chat_links = chat_names.get((scope(a), raw), [])
        if same_span and same_span.kind == "nickname" and same_span.reason in {"发言者", "通话方"} and chat_links:
            names = {link["name"] for link in chat_links}
            if len(names) == 1:
                extra.append(Hit(a, b, "person", "全文称呼", 103))
                targets[a, b] = next(iter(names)), [link["start"] for link in chat_links]
            continue
        matches = bindings.get((scope(a), raw, unit, source(a)), {})
        if not matches and source(a) is None:
            aliases = bank_aliases.get(raw, ())
            names = {link["name"] for link in aliases}
            evidence = [(link["start"], "organization") for link in aliases if link["start"] < a]
            if len(names) == 1 and evidence:
                matches = {next(iter(names)): evidence}
        if len(matches) != 1:
            continue
        name, evidence = next(iter(matches.items()))
        if any(at in rejected for at, _ in evidence):
            continue
        kind = evidence[0][1]
        if chat_links:
            continue
        if (WEAK_TITLE.fullmatch(raw) or kind == "organization"
                or same_span and same_span.end == b and same_span.kind in {"person", "nickname"}):
            extra.append(Hit(a, b, kind, "全文称呼", 101))
            targets[a, b] = name, [at for at, _ in evidence]

    return targets, scope, extra, links


def names_in_statements(text: str) -> list[Hit]:
    shortest_name = NAME.replace("{2,6}", "{2,6}?")
    rules = (
        re.compile(r"(?:登记|注册|开户)在(" + NAME + r")名下"),
        re.compile(r"[，,；;。](" + shortest_name + r")(?:声称|称|说|自述)(?:曾经|曾|一直)?(?:实际)?使用"),
        re.compile(r"(?:实际由|交由|委托)(" + NAME + r")(?:实际)?(?:使用|代收|经办)"),
    )
    return [Hit(m.start(1), m.end(1), "person", "关系中的姓名", 74)
            for rule in rules for m in rule.finditer(text) if has_surname(m[1])]


def identity_evidence(text: str, hits: list[Hit], *, stage=QwenRules.LEGACY):
    """Only a name and its attached full identity number distinguish namesakes."""
    result = {}
    for i, h in enumerate(hits):
        if h.kind != "id_card" or h.priority < 85 or i == 0:
            continue
        who = hits[i-1]
        if who.kind != "person":
            continue
        if who.priority < 65 and not (
            stage >= QwenRules.PERSON_IDENTITY_DISPLAYS and who.reason in QWEN_REASONS
            and PERSON_ROLE_BEFORE_ID.search(text, max(0, who.start - 20), who.start)
        ):
            continue
        if h.start - who.end > 30 or not LABEL_BEFORE_ID.fullmatch(text[who.end:h.start]):
            continue
        value = re.sub(r"\W", "", text[h.start:h.end].translate(WIDTH)).upper()
        if not (re.fullmatch(r"\d{15}", value) or re.fullmatch(r"\d{17}[\dX]", value) and _id18_checksum_ok(value)):
            continue
        result[(who.start, who.end)] = value
    return result
