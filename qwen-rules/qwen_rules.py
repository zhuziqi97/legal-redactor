"""Use the frozen case rules in the desktop preview with native inference over stdio."""
from bisect import bisect_right
from collections import defaultdict
from itertools import accumulate
import json
import re
import sys

from legal_redactor.case_context import choose
from legal_redactor.case_fields import NUMBER_KINDS, ROLE, TITLE, read_fields
from legal_redactor.case_model import CONTEXT, LABELS, PUNCT, WEAK_TITLE_SPAN
from legal_redactor.case_pipeline import build_plan
from legal_redactor.case_profile import QwenRules


def send(message):
    print(json.dumps(message, separators=(",", ":")), flush=True)


def windows(text):
    cursor = 0
    while cursor < len(text):
        stop = min(len(text), cursor + 384)
        if stop < len(text):
            matches = list(PUNCT.finditer(text, cursor + 192, stop))
            if matches:
                stop = matches[-1].end()
        yield max(0, cursor - 48), min(len(text), stop + 48), cursor, stop
        cursor = stop


class NativePredictions:
    rules_stage = QwenRules.SINGLE_SPACE_SIGNATURES

    def scan(self, text, free, known):
        definite = sorted((hit for hit in known if hit.priority >= 95), key=lambda hit: hit.start)
        starts = [hit.start for hit in definite]
        ends = list(accumulate((hit.end for hit in definite), max))
        groups = defaultdict(lambda: defaultdict(list))
        for passage in free:
            value = passage.value(text)
            covered = bisect_right(starts, passage.start) - 1
            if not value.strip() or covered >= 0 and passage.end <= ends[covered]:
                continue
            for start, end, lower, upper in windows(value):
                prefix = passage.context + "\n" if passage.context and start == 0 else ""
                content = prefix + value[start:end]
                group = bool(CONTEXT.search(content))
                groups[group][content].append((passage, value, start, end, lower, upper, len(prefix)))

        hits = []
        for texts in groups.values():
            unique = list(texts)
            for first in range(0, len(unique), 8):
                batch = unique[first:first + 8]
                send({"predict": batch})
                predictions = json.loads(sys.stdin.readline())
                for content, spans in zip(batch, predictions, strict=True):
                    for passage, value, start, end, lower, upper, prefix in texts[content]:
                        for span in spans:
                            a, b = (start + span[key] - prefix for key in ("start", "end"))
                            if span["label"] == "keep":
                                a, b = max(a, lower), min(b, upper)
                                if a < b:
                                    hits.append(passage.project(a, b, "keep", "Qwen保留", 0))
                                continue
                            if not (start <= a < b <= end and lower <= (a + b) // 2 < upper):
                                continue
                            kind = LABELS[span["label"]]
                            name = value[a:b]
                            if (len(name) < 2 or re.search(r"[\r\n\f]", name) or ROLE.fullmatch(name)
                                    or TITLE.fullmatch(name) or kind == "person" and WEAK_TITLE_SPAN.fullmatch(name)):
                                continue
                            hits.append(passage.project(a, b, kind, "Qwen-ONNX", 60))
        return hits


def main():
    sys.stdin.reconfigure(encoding="utf-8")
    request = json.loads(sys.stdin.readline())
    text, registry = request["text"], request["registry"]
    displays = request["displays"]
    used = {item["replacement"] for item in registry.values()} | set(displays.values())
    next_id = max(map(int, registry), default=0) + 1
    reserve = sorted(set(request["reserved"]) - used)
    for offset, code in enumerate(reserve):
        registry[str(next_id + offset)] = {"kind": "reserved", "value": code, "replacement": code}
    registry[str(next_id + len(reserve))] = {
        "kind": "reserved", "value": "", "replacement": "", "areas": request["areas"],
    }
    model = NativePredictions()
    csv_input = request.get("csv_input", False)
    plan = build_plan(text, registry, model, doc=request["doc"], displays=displays, csv_input=csv_input)
    fields = read_fields(text, stage=model.rules_stage, csv_input=csv_input)
    values = [
        {"start": hit.start, "end": hit.end, "kind": "number" if hit.kind == "plate" else hit.kind}
        for hit in choose(h for h in fields.hits if h.kind == "keep" or fields.within_csv_cell(h.start, h.end))
        if hit.priority >= 86 and hit.kind in NUMBER_KINDS | {"case_number", "social", "email", "uscc", "plate"}
    ]
    send({"plan": plan, "values": values})


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # The child never emits source text or traceback to desktop diagnostics.
        send({"error": "本地脱敏规则处理失败（" + type(error).__name__ + "）。"})
