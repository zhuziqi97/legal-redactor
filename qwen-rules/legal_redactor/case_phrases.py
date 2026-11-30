"""Compose adjacent named units and addresses using the original character offsets."""

from collections import defaultdict
from functools import lru_cache
import gzip
from itertools import chain
from pathlib import Path
import re

from .case_fields import Hit, administrative_parts, housing_end, organization_value
from .case_organizations import ORDINAL, PUBLIC_PATTERN, REGIONAL_UNIT
from .case_profile import MASKED_LOCATION_CUE, QwenRules, is_model_hit

DATA = Path(__file__).with_name("lexicon")
LOCAL_UNIT = re.compile(
    r"(?:人民)?政府(?:办公室)?|(?:职业技术|技术|技师)学院|(?:工商行政|市场监督)管理局"
    rf"|(?:民政|司法|税务|财政)局|{ORDINAL}看守所"
)
SPECIAL = re.compile(r"(?:铁路运输|知识产权|海事|金融|互联网)(?:中级|高级)?(?:人民)?法院")
SUBUNIT = re.compile(r"(?P<name>[一-鿿]{0,6}?)(?P<type>派出所|分局|总队|支队|大队)")
LINK = re.compile(
    r"以及|或者|出具|收到|提出|申请|工作|出警|民警|负责|转送|所属|另一|[向由在的是与将后其某该到]"
)
VILLAGE = re.compile(r"([一-鿿]{1,5}?)(?:社区|行政村|村)")
SETTLEMENT = re.compile(r"(?:新区|开发区|园区|街道|镇|村|乡|县|区|市|省)$")
ADDRESS_LABEL = re.compile(r"(?:户籍地址|户籍地|住址|住所地?|地址)(?:在|位于)?[：: ]*$")
ZONE = re.compile(r"([一-鿿]{1,7}?)(?:开发区|园区)")
MASK = re.compile(r"[＊*×某Xx]")
MASKED_ROAD = re.compile(r"(?:[＊*×某Xx]+(?:大道|街道|路|街|巷|弄))+(?:(?P<door>\d+(?:[-－]\d+)?号)|[＊*×某Xx]+号)")
MASKED_PROJECT = re.compile(r"[＊*×Xx]{2,}(?:片区|地块)")
# Publishers replace all or part of a residential site's name; the following
# building and unit may still be literal. A bare mask needs a multi-level value.
ANONYMOUS_SITE = re.compile(r"(?:某+|[×＊*Xx]+)(?P<site>(?:[一-鿿]{0,4}?)(?:小区|社区|花园|家园|公寓|住宅楼|大厦))?")
FLOORS = re.compile(r"(?:、[ \t]*(?:地下)?\d+(?:楼|层))+")
WARD = re.compile(r"(?:住院部|门诊部)(?:[一-鿿]{1,4}?科)?")
MOTION = re.compile(r"(?:去到|前往|去|到|从|往|在)$")
ADDRESS_LEAD = re.compile(r"(?:户籍地址|户籍地|住所地?|住址)[：:]?(?:位于|在)?|(?:居住在|居住于|住在|位于|坐落于|到达|前往|从|往|在|到)")
COURT_UNIT = re.compile(r"(?:执行局|立案庭|(?:民事|刑事|行政|执行)?审判(?:第[一二三四五六七八九十\d]+)?庭)(?!长)")
TAX_UNIT = re.compile(rf"(?:{ORDINAL})?稽查局(?!长)")
LEGAL_FORM = re.compile(r"(?:（[一-鿿]{2,6}）|\([一-鿿]{2,6}\))?(?:股份有限公司|有限责任公司|有限公司)")
REGIONAL_BRANCH = re.compile(r"([一-鿿]{1,16}?)(分公司|分行|支行)")


def named_unit_end(text, start, end):
    if text.endswith("法院", start, end):
        child = COURT_UNIT.match(text, end)
    elif text.endswith("税务局", start, end):
        child = TAX_UNIT.match(text, end)
    elif text.endswith(("医院", "病院"), start, end):
        child = WARD.match(text, end)
        if child and LINK.search(child[0]):
            return end
    else:
        return end
    return child.end() if child else end


@lru_cache(maxsize=1)
def vocabulary():
    codes = defaultdict(set)
    towns = defaultdict(lambda: defaultdict(set))
    cities = set()
    with gzip.open(DATA / "districts.tsv.gz", "rt", encoding="utf-8") as rows:
        for line in rows:
            code, name = line.rstrip().split("\t")
            if len(code) == 9:
                for parent in (code[:4], code[:6]):
                    towns[parent][name[0]].add(name)
            else:
                codes[name].add(code)
                if name.endswith("市"):
                    cities.add(name[:-1])
    initial = defaultdict(list)
    for term in codes:
        initial[term[0]].append(term)
    for values in initial.values():
        values.sort(key=len, reverse=True)
    return codes, towns, initial, cities


@lru_cache(maxsize=1)
def common_places():
    return frozenset((DATA / "generic_places.txt").read_text(encoding="utf-8").splitlines())


def regional_branch_end(text, start, end):
    """Attach a contiguous, geographically named branch of a compatible parent."""
    parent = text[start:end]
    bank_at = parent.rfind("银行")
    bank = bank_at >= 0 and (bank_at + 2 == len(parent) or LEGAL_FORM.fullmatch(parent, bank_at + 2) is not None)
    if not bank and not parent.endswith(("有限公司", "有限责任公司")):
        return end
    cursor = end
    if parent.endswith("银行") and (suffix := LEGAL_FORM.match(text, cursor)):
        cursor = suffix.end()
    regions, towns, _, cities = vocabulary()
    allowed = ("分行", "支行") if bank else ("分公司",)
    while child := REGIONAL_BRANCH.match(text, cursor):
        region, kind = child.groups()
        if kind not in allowed:
            break
        if region not in regions and region not in cities:
            # A local bank often uses its city as its name prefix and omits 镇
            # in a branch name. Match only towns in that parent's jurisdiction.
            forms = {region, region + "镇", region + "乡", region + "街道"}
            if len(region) < 2 or not any(
                forms.intersection(towns.get(code, {}).get(region[0], ()))
                for n in range(2, len(parent) + 1)
                for code in chain(regions.get(parent[:n], ()), regions.get(parent[:n] + "市", ()))
            ):
                break
        end = cursor = child.end()
        if kind != "分行":
            break
        allowed = ("支行",)
    return end


def named_branches(text, evidence):
    parents = {m.span() for m in PUBLIC_PATTERN.finditer(text) if m[0].endswith("银行")}
    for h in evidence:
        if h.kind != "organization":
            continue
        value = h.value(text)
        bank = value.find("银行")
        parent = value[:bank+2] if bank > 0 else value
        if not MASK.search(parent) and not LINK.search(parent) and organization_value(parent):
            parents.add((h.start, h.start + len(parent)))
    for start, end in parents:
        full_end = regional_branch_end(text, start, end)
        if full_end > end:
            yield Hit(start, full_end, "organization", "具名单位与辖区分支", 88)


def police_end(text, end):
    # 分局 can govern stations or teams; peer units joined by 与/、 stay separate.
    level = 0
    while child := SUBUNIT.match(text, end):
        name, typ = child.groups()
        rank = {"分局": 1, "总队": 1, "支队": 2, "大队": 3, "派出所": 4}[typ]
        if rank <= level or LINK.search(name) or not name:
            break
        level, end = rank, child.end()
        if typ == "派出所":
            break
    return end


def territorial_prefixes(text):
    """Yield contiguous administrative names with compatible parent codes."""
    codes, _, initial, _ = vocabulary()
    areas = {}
    for a, c in enumerate(text):
        for term in initial.get(c, ()):
            if text.startswith(term, a):
                areas[a] = term
                break
    for start, term in areas.items():
        pos = start + len(term)
        parents = codes[term]
        while pos in areas:
            child = areas[pos]
            compatible = {c for c in codes[child] if any(c != p and c.startswith(p) for p in parents)}
            if not compatible:
                break
            parents = compatible
            pos += len(child)
        yield start, pos, parents


def territorial_names(text, *, recovery_only=False):
    _, towns, _, cities = vocabulary()
    for start, pos, parents in territorial_prefixes(text):
        names = {word for p in parents for word in towns.get(p, {}).get(text[pos : pos + 1], ())}
        town = max((word for word in names if text.startswith(word, pos)), default="", key=len)
        cursor = pos + len(town)
        # Some texts omit 街道 after its registered short name. Only interpret
        # that form here when the next components make an actual address.
        short_end = cursor
        if not town:
            for name in names:
                if name.endswith("街道") and text.startswith(name[:-2], pos) and MASKED_ROAD.match(text, pos + len(name) - 2):
                    short_end = pos + len(name) - 2
                    break
        masked_road = MASKED_ROAD.match(text, short_end)
        if masked_road:
            yield Hit(start, short_end, "address", "遮名道路中的地域", 96)
            if masked_road["door"]:
                yield Hit(*masked_road.span("door"), "address", "遮名道路中的门牌", 96)
            continue
        if recovery_only:
            if town and MASKED_PROJECT.match(text, cursor):
                yield Hit(start, cursor, "address", "遮名道路中的地域", 96)
            continue
        office = LOCAL_UNIT.match(text, cursor) or REGIONAL_UNIT.match(text, cursor)
        if office:
            end = police_end(text, office.end()) if office[0] == "公安局" else office.end()
            end = named_unit_end(text, start, end)
            yield Hit(start, end, "organization", "地域与完整单位", 88)
            continue
        village = VILLAGE.match(text, cursor) if town else None
        office_type = "办事处" if town.endswith("街道") else ""
        if village and not LINK.search(village[1]) and not village[0].endswith(("农村", "城中村")):
            cursor = village.end()
            office_type = "居民委员会" if village[0].endswith("社区") else "民委员会"
        if town:
            # The same locality can head the name of its governing office.
            if office_type and text.startswith(office_type, cursor):
                yield Hit(start, cursor + len(office_type), "organization", "基层单位与辖区", 88)
                continue
            yield Hit(start, cursor, "address", "连续辖区及聚落", 75)
        if ADDRESS_LABEL.search(text[max(0, start - 12) : start]):
            zone = ZONE.match(text, cursor)
            if zone and not LINK.search(zone[1]) and MASK.match(text, zone.end()):
                yield Hit(start, zone.end(), "address", "住所中的已知地域", 100)
    for court in SPECIAL.finditer(text):
        for start in range(max(0, court.start() - 9), court.start() - 1):
            if text[start : court.start()] in cities:
                yield Hit(start, court.end(), "organization", "地域与专门法院", 88)
                break


def complete_phrases(text, predicted, fields, existing, language, *, stage=QwenRules.LEGACY):
    evidence = [
        h
        for h in (*predicted, *fields, *existing, *language)
        if h.kind in {"address", "organization"} and h.reason != "org_suffix"
    ]
    result = []
    if stage >= QwenRules.RECOVERY and MASKED_LOCATION_CUE.search(text):
        result.extend(territorial_names(text, recovery_only=True))
    # A national parent can directly precede its territorial unit in a single
    # legal name. A preceding verb or conjunction breaks this composition.
    parents = {h.end: h.start for h in evidence
               if h.kind == "organization" and h.value(text).endswith("税务总局")}
    for site in ANONYMOUS_SITE.finditer(text):
        end = housing_end(text, site.end(), anchored=bool(site["site"]))
        if end > site.end():
            result.append(Hit(site.end(), end, "address", "已隐名处所的可见房号", 103))
            # An enclosing model span may also contain the anonymous middle.
            # Keep only the independently parsed administrative prefix.
            for h in evidence:
                if h.kind == "address" and h.start < site.start() and h.end >= site.end():
                    prefix = text[h.start:site.start()]
                    regions = list(administrative_parts(prefix))
                    if regions and regions[-1][3] == len(prefix):
                        result.append(Hit(h.start, site.start(), "address", "已隐名处所前的辖区", 103))
    territory = territorial_names(text) if stage < QwenRules.BOUNDARIES else ()
    for h in chain(territory, named_branches(text, evidence)):
        if h.kind == "organization" and h.start in parents and "税务局" in h.value(text):
            h = Hit(parents[h.start], h.end, h.kind, "上级机关与辖区下属单位", h.priority)
        # Reject a fragment that would take characters away from an overlapping name.
        if all(
            k.end <= h.start
            or k.start >= h.end
            or h.start <= k.start <= k.end <= h.end
            or k.kind == "address"
            and h.reason == "住所中的已知地域"
            and MASK.search(k.value(text))
            for k in evidence
        ):
            if h.kind == "organization":
                # Give a complete legal name the same rank as its strongest
                # enclosed unit. The shared start then selects the full span.
                enclosed = (k.priority for k in evidence if k.kind == h.kind and h.start <= k.start and k.end <= h.end)
                priority = max(h.priority, max(enclosed, default=0))
                h = Hit(h.start, h.end, h.kind, h.reason, priority)
            result.append(h)
    for h in evidence:
        value = h.value(text)
        if h.kind == "organization":
            end = named_unit_end(text, h.start, h.end)
            if end > h.end:
                result.append(Hit(h.start, end, h.kind, "具名机构与直属部门", max(69, h.priority)))
        if h.kind != "address":
            continue
        if value.endswith(("园", "苑", "小区", "公寓", "大厦", "号")) and not MASK.search(value):
            end = housing_end(text, h.end)
            if end > h.end and not any(
                other.kind == "address" and other.start <= h.start and end <= other.end
                and (other.start < h.start or end < other.end)
                for other in evidence
            ):
                result.append(Hit(h.start, end, "address", "已知处所与房号", max(88, h.priority)))

        if (
            is_model_hit(h, stage)
            and value[:1] in {"到", "从", "往", "在"}
            and SETTLEMENT.search(value[1:])
        ):
            # A detached locative leaves a plausible complete named locality.
            if len(value) >= 4 and (value[1:] in vocabulary()[0] or value.endswith(("新区", "街道"))):
                result.append(Hit(h.start + 1, h.end, h.kind, "去向与地域边界", h.priority + 1))
        lead = ADDRESS_LEAD.match(value)
        if is_model_hit(h, stage) and lead:
            regional = vocabulary()[2].get(value[lead.end() : lead.end() + 1], ())
            if any(value.startswith(term, lead.end()) for term in regional):
                result.append(
                    Hit(h.start + lead.end(), h.end, h.kind, "正文地域起点", h.priority + 1)
                )
        if value.endswith("的") and SETTLEMENT.search(value[:-1]):
            result.append(Hit(h.start, h.end - 1, h.kind, "地域与所属助词", h.priority + 1))
        if value.endswith(("楼", "层", "室")) and re.search(r"\d+(?:楼|层|室)$", value):
            floors = FLOORS.match(text, h.end)
            if floors:
                result.append(Hit(h.start, floors.end(), h.kind, "同址并列楼室", h.priority))
    return result
