"""Default disclosure policy for replies sent to the configured DingTalk peer."""

import dataclasses
import json
import re
import unicodedata


HANDOFF = "这部分需要人工确认。"
OWNER_PRIVACY_REPLY = "这条涉及本账号所有者的个人资料，无法查询或提供。"
OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": ["direct", "summary", "handoff"]},
        "answer": {"type": "string"},
    },
    "required": ["decision", "answer"],
    "additionalProperties": False,
}

# Additional checks for common sensitive forms that can escape a draft review.
SENSITIVE_OUTPUT = re.compile(
    r"""(?ix)
    -----BEGIN[^\n]*PRIVATE[ ]KEY----- |
    (?:\bBearer[ \t]+[A-Za-z0-9._~+/=-]{8,} |
       (?:api[_ -]?key|access[_ -]?token|client[_ -]?secret|password|token|密码|令牌)
       [ \t]*["']?[ \t]*[:=：][ \t]*["']?[A-Za-z0-9_.$!@%+/=-]{6,}) |
    \b(?:AKIA[A-Z0-9]{16}|(?:gh[pousr]_|sk-)[A-Za-z0-9_-]{12,})\b |
    (?:/Users/|/home/|~/)(?=\S) |
    (?<![\d.])(?:(?:127|10)(?:\.\d{1,3}){3}|
      (?:192\.168|172\.(?:1[6-9]|2\d|3[01]))(?:\.\d{1,3}){2})(?![\d.]) |
    \x60{3}
    """
)

PERSONNEL_RECORD = re.compile(
    r"档案|个人|薪[酬资水]|工资|奖金|手机号|电话|邮箱|地址|家庭|婚姻|证件|身份证|"
    r"银行|工号|学[历位]|生日|年龄|入离职|入职|离职|调岗|部门|岗位|考勤|请假|履历|"
    r"联系方式|是谁|哪里人|多大|哪年|查.{0,4}信息"
)


def normalize(text):
    return "".join(char for char in unicodedata.normalize("NFKC", text).casefold()
                   if unicodedata.category(char) != "Cf")


@dataclasses.dataclass(frozen=True)
class OwnerPrivacy:
    name: str
    identifiers: tuple[str, ...] = ()

    def matches(self, text):
        normalized = normalize(text)
        compact = re.sub(r"[\s()\-]", "", normalized)
        identifiers = (re.sub(r"[\s()\-]", "", normalize(term)) for term in self.identifiers)
        if any(term and term in compact for term in identifiers):
            return True
        name = re.sub(r"[\s()\-]", "", normalize(self.name))
        return bool(name and name in compact and PERSONNEL_RECORD.search(normalized))


def prepare_reply(raw, limit, owner=None):
    """Return a sendable answer and a non-sensitive decision for local logs."""
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return HANDOFF, "invalid"
    if not isinstance(payload, dict) or set(payload) != {"decision", "answer"}:
        return HANDOFF, "invalid"
    decision = payload["decision"]
    answer = payload["answer"]
    if decision == "handoff":
        return HANDOFF, "handoff"
    if decision not in ("direct", "summary") or not isinstance(answer, str):
        return HANDOFF, "invalid"
    answer = answer.strip()
    if not answer or len(answer) > limit:
        return HANDOFF, "invalid"
    if owner and owner.matches(answer):
        return OWNER_PRIVACY_REPLY, "owner_private"
    if SENSITIVE_OUTPUT.search(normalize(answer)):
        return HANDOFF, "sensitive"
    return answer, decision
