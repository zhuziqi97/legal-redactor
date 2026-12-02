"""Local, batched span extraction using the published Otter checkpoint."""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import re

from .case_context import SHORT_CORRECTION
from .case_fields import Hit, Passage, PERSON_VALUE, ROLE, TITLE
from .suspects import COMPOUND_SURNAMES, has_surname

LABELS = {"person": "person", "organization": "organization", "location": "address"}
SOCIAL = {"chat nickname": "nickname", "social media account": "social"}
PUNCT = re.compile(r"[。！？；，]")
SOCIAL_FIELD = r"(?:微信(?:号|账号|昵称)|社交账号|昵称|显示名|备注名|网名|绰号|联系人备注)"
CONTEXT = re.compile(SOCIAL_FIELD)
SOCIAL_VALUE_LEAD = re.compile(
    rf"{SOCIAL_FIELD}(?:叫|为|是|改为)?[：:\s“\"「]*$|(?:用|加)(?:微信|QQ)[：:\s“\"「]+$"
)
WEAK_TITLE_SPAN = re.compile(r"[\u3400-\u9fff](?:总|经理|主任|老师|师傅|老板|律师)(?:是|说|称|的|吗|呢)?")
PARTY_BEFORE_NAME = re.compile(r"(?:原告|被告人?|上诉人|申请人|第三人|证人)[：:\s]*$")

def _windows(text: str, start: int, end: int):
    cursor = start
    while cursor < end:
        stop = min(end, cursor + 192)
        if stop < end:
            split = list(PUNCT.finditer(text, cursor + 96, stop))
            if split:
                stop = split[-1].end()
        yield max(start, cursor - 24), min(end, stop + 24), cursor, stop
        cursor = stop


class LocalOtter:
    def __init__(self, path: Path, device: str):
        if not (path / "config.json").is_file() or not (path / "model.safetensors").is_file():
            raise ValueError(f"找不到本地 Otter 文件：{path}。提供 --model-dir，或明确使用 --rules-only。")
        import os

        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
        os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
        import torch
        from transformers import AutoModel

        torch.set_num_threads(min(4, torch.get_num_threads()))
        if device == "auto":
            device = "cuda" if torch.cuda.is_available() else "cpu"
        self.model = AutoModel.from_pretrained(
            str(path.resolve()), local_files_only=True, trust_remote_code=True, use_safetensors=True,
        ).to(device).eval()
        self.device = device

    def scan(self, text: str, free: list[Passage], known: list[Hit]) -> list[Hit]:
        return scan_candidates(text, free, known, self.model.predict)


def scan_candidates(text: str, free: list[Passage], known: list[Hit], predict, progress=None, *, observe=None) -> list[Hit]:
    definite = [hit for hit in known if hit.priority >= 95]
    established_people = {hit.value(text) for hit in definite if hit.kind == "person"}
    groups = defaultdict(list)
    for passage in free:
        start, end = passage.start, passage.end
        value = passage.value(text)
        if not value.strip() or any(hit.start <= start and end <= hit.end for hit in definite):
            continue
        prefix = passage.context + "\n" if passage.context else ""
        for window in _windows(value, 0, len(value)):
            a, b, _, _ = window
            local_prefix = prefix if a == 0 else ""
            kinds = LABELS | SOCIAL if CONTEXT.search(local_prefix) or CONTEXT.search(value, a, b) else LABELS
            groups[tuple(kinds)].append((*window, local_prefix, passage, value))

    total = sum(map(len, groups.values()))
    completed = 0
    candidates = []
    for labels, windows in groups.items():
        types = LABELS | SOCIAL
        for i in range(0, len(windows), 8):
            batch = windows[i:i + 8]
            results = predict(
                [prefix + value[a:b] for a, b, _, _, prefix, _, value in batch],
                list(labels), threshold=0.30, batch_size=8,
            )
            completed += len(batch)
            if progress:
                progress(completed, total)
            for (start, end, lo, hi, prefix, passage, value), hits in zip(batch, results, strict=True):
                for item in hits:
                    a = start + item["start"] - len(prefix)
                    b = start + item["end"] - len(prefix)
                    if (not (start <= a < b <= end and lo <= (a + b) // 2 < hi)
                            or re.search(r"[\r\n\f]", value[a:b])):
                        continue
                    kind = types[item["label"]]
                    if observe is not None:
                        observe(passage.project(a, b, kind, "模型原始区间", 60))
                    if kind in SOCIAL.values():
                        answering = CONTEXT.search(prefix) and prefix.rstrip().endswith(("?", "？"))
                        line_start = 1 + max(start - 1, value.rfind("\n", start, a), value.rfind("\r", start, a))
                        correction = SHORT_CORRECTION.match(value, line_start) if answering and kind == "nickname" else None
                        answer_start = correction.end() if correction else line_start
                        a = max(a, answer_start)
                        if a >= b:
                            continue
                        lead = (prefix if a - start < 24 else "") + value[max(start, a - 24):a]
                        short_answer = (answering
                                        and re.fullmatch(r'(?:答[：:]\s*)?(?:是|叫)?[“"「\s]*',
                                                         value[answer_start:a]))
                        if not (SOCIAL_VALUE_LEAD.search(lead) or short_answer):
                            continue
                    left = (text[max(0, passage.start-10):passage.start] + value[max(0, a-10):a])[-10:] if a < 10 else value[a-10:a]
                    if kind in {"person", "organization"} and value[b-1] == "系":
                        name = value[a:b-1]
                        if (PERSON_VALUE.fullmatch(name) and has_surname(name)
                                and (len(name) <= 3 or name.startswith(COMPOUND_SURNAMES))
                                and PARTY_BEFORE_NAME.search(left)
                                and b < end and value[b] not in "，。；、！？,.;!?）)"):
                            b -= 1
                            kind = "person"
                    if kind == "person" and b - a > 2 and value[b-1] in "的吗呢" and value[a:b] not in established_people:
                        b -= 1
                    if kind == "organization" and value[b-1] == "的":
                        b -= 1
                    name = value[a:b]
                    if (ROLE.fullmatch(name) or TITLE.fullmatch(name) or len(name) < 2
                            or kind == "person" and WEAK_TITLE_SPAN.fullmatch(name)):
                        continue
                    candidates.append(passage.project(a, b, kind, "Otter", 60))
    return candidates
