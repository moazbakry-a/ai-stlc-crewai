"""Credential/secret redaction for logs, evidence, reports and anything that could reach an LLM prompt."""
from __future__ import annotations

import re
from typing import Iterable

REDACTED = "[REDACTED]"
_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}"), "Bearer " + REDACTED),
    (re.compile(r"(?i)\bBasic\s+[A-Za-z0-9+/=]{12,}"), "Basic " + REDACTED),
    (re.compile(r"(?i)(\"?(?:password|passwd|pwd|secret|api[_-]?key|access[_-]?key|token|authorization)\"?\s*[:=]\s*\"?)([^\s\"',;&}]{3,})"),
     r"\1" + REDACTED),
    (re.compile(r"\b(?:sk|gsk|ghp|xox[bap])[-_][A-Za-z0-9_-]{16,}"), REDACTED),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}"), REDACTED),
    (re.compile(r"(://[^/\s:@]+:)([^@\s/]+)(@)"), r"\1" + REDACTED + r"\3"),
]
# literal credentials in generated code: password = "abc", {"Authorization": "Bearer abc"}, token='xyz'
_CODE_CRED = re.compile(r"""(?ix)
    (?:password|passwd|pwd|secret|api[_-]?key|token|authorization)["']?\s*[:=]\s*["']
    (?!\$\{|\s*["'])(?P<val>[^"']{4,})["']""")
_SAFE_VALUE = re.compile(r"(?i)^(\$\{.*\}|<.*>|\{\{.*\}\}|changeme|placeholder|xxx+|\*+|none|null|true|false)$")


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    if not text:
        return text
    for s in sorted({s for s in secrets if s and len(s) >= 4}, key=len, reverse=True):
        text = text.replace(s, REDACTED)
    for pat, repl in _PATTERNS:
        text = pat.sub(repl, text)
    return text


def contains_secret(text: str, secrets: Iterable[str]) -> list[str]:
    """Return which known secret values (masked) appear verbatim in text."""
    hits = []
    for s in secrets:
        if s and len(s) >= 4 and s in text:
            hits.append(s[:1] + "***" + s[-1:])
    return hits


def find_hardcoded_credentials(code: str) -> list[tuple[int, str]]:
    """Heuristic scan of generated code. Reads from os.environ / placeholders are fine; string literals are not."""
    out: list[tuple[int, str]] = []
    for no, line in enumerate(code.splitlines(), 1):
        if "os.environ" in line or "getenv" in line:
            continue
        for mt in _CODE_CRED.finditer(line):
            if not _SAFE_VALUE.match(mt.group("val").strip()):
                out.append((no, line.strip()[:120]))
                break
    return out
