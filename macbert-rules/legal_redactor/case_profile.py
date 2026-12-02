"""Cumulative Qwen experiments. The default pipeline remains the Otter baseline."""

from enum import IntEnum
import re


class QwenRules(IntEnum):
    LEGACY = 0
    OCCURRENCES = 1
    MASKED_ADDRESSES = 2
    BOUNDARIES = 3
    MODEL_CONTEXT = 4
    IDENTIFIERS = 5
    CSV = 6
    ORGANIZATIONS = 7
    RECOVERY = 8
    LOCATION_CONTEXT = 9
    ORGANIZATION_CONTEXT = 10
    ORGANIZATION_SENTENCES = 11
    ENGLISH_ORGANIZATIONS = 12
    EXPLICIT_IDENTIFIERS = 13
    PERSON_CORRESPONDENCE = 14
    EXPLICIT_CONTACTS = 15
    BOUNDARY_RECOVERY = 16
    ADDRESS_AND_OFFICE_FIELDS = 17
    ADDRESS_AND_PROSE_BOUNDARIES = 18
    PERSON_IDENTITY_DISPLAYS = 19
    CONSOLIDATED_BOUNDARIES = 20
    ANSWER_IDENTIFIERS = 21
    SINGLE_SPACE_SIGNATURES = 22
    ROOM_LABEL_CONTEXT = 23
    MODEL_ADDRESS_STRUCTURE = 24
    MASKED_BUILDING_PREFIX = 25
    RESEARCH_PROJECT_LOCATION = 26
    HIGHWAY_CHAINAGE = 27


PROCEDURAL_ROLE = re.compile(
    r"(?:(?:一审|二审|原审|再审|初审|执行|受理|审理|上级|当地)法院|本院|法院|"
    r"(?:一审|二审|原审|再审|执行)?(?:原告|被告人?|申请人|被申请人|第三人|上诉人|被上诉人|被执行人)|"
    r"申请执行人|债务人|债权人|管理人|破产管理人|复议机关|被复议机关|赔偿义务机关|"
    r"辩护人|公诉人|代理人|诉讼代理人|法定代表人|案外人|当事人|原告方|被告方)"
)

QWEN_REASONS = {"Qwen", "Qwen-ONNX"}
MASKED_LOCATION_CUE = re.compile(r"[＊*×某XxＸｘ]+(?:大道|街道|路|街|巷|弄|片区|地块|区|县|镇|乡|村)")
RECOVERY_CUE = re.compile(
    rf"{MASKED_LOCATION_CUE.pattern}|[（(]\s*(?:以下)?简称[^）)\r\n]{{0,30}}银行[^）)\r\n]{{0,20}}(?:支行|分行)|"
    r"与[一-鿿]{2,}(?:签订|签署|签了)(?:了)?(?:一份|该|上述)?(?:协议|合同)"
)


def rules_for_model(model):
    stage = getattr(model, "rules_stage", None)
    return stage if isinstance(stage, QwenRules) else QwenRules.LEGACY


def is_model_hit(hit, stage=QwenRules.LEGACY):
    return hit.reason == "Otter" or stage >= QwenRules.MODEL_CONTEXT and hit.reason in QWEN_REASONS
