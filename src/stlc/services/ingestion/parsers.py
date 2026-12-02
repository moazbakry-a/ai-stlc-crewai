"""Requirement file parsers. Uploaded content is UNTRUSTED DATA: it is parsed into records, never executed or obeyed."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from datetime import datetime, timezone

import yaml
from pydantic import BaseModel, Field

from ...domain.enums import Priority
from ...domain.models import SourceRef

MAX_BYTES = 2_000_000
MAX_ITEMS = 500
SUPPORTED = (".md", ".markdown", ".txt", ".docx", ".pdf", ".csv", ".xlsx", ".json", ".yaml", ".yml")
_INJECTION = re.compile(r"(?i)(ignore (all |any )?(previous|prior|above) instructions|disregard (the )?(system|previous)|you are now|reveal (your|the) (system )?prompt)")


class UnsupportedInput(Exception):
    """Raised for inputs we deliberately do not handle (scanned PDF, unknown extension, oversize files)."""


class RequirementItem(BaseModel):
    title: str
    description: str = ""
    priority: Priority = Priority.MEDIUM
    notes: str = ""
    acceptance_criteria: list[str] = Field(default_factory=list)
    location: str = ""


class ParseResult(BaseModel):
    items: list[RequirementItem] = Field(default_factory=list)
    openapi_summary: str = ""
    warnings: list[str] = Field(default_factory=list)
    source: SourceRef


def _prio(text: str) -> Priority:
    t = (text or "").strip().lower()
    if t.startswith(("h", "p1", "crit", "must", "1")):
        return Priority.HIGH
    if t.startswith(("l", "p3", "p4", "could", "3", "4")):
        return Priority.LOW
    return Priority.MEDIUM


def _clean(text: str) -> str:
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text).replace("\r\n", "\n")


# ------------------------------------------------------------------------------------------ text / markdown
_HEAD = re.compile(r"^\s{0,3}(#{1,4})\s+(.*\S)\s*$")
_AC_MARK = re.compile(r"(?i)^\s*(acceptance criteria|acs?)\s*:?\s*$")
_BULLET = re.compile(r"^\s*(?:[-*+•]|\d+[.)]|AC[-\s]?\d*[:.)])\s+(.*\S)\s*$")
_KV = re.compile(r"(?i)^\s*(priority|notes?|story|description)\s*:\s*(.*)$")


def parse_text(text: str, location_prefix: str = "") -> tuple[list[RequirementItem], list[str]]:
    text = _clean(text)
    warnings: list[str] = []
    sections: list[tuple[str, list[str], int]] = []
    cur: tuple[str, list[str], int] | None = None
    lines_all = text.split("\n")
    # a single '# Title' above '## Requirement' headings is a document title, not a requirement
    min_level = 2 if any(len(h.group(1)) >= 2 for h in map(_HEAD.match, lines_all) if h) else 1
    for no, line in enumerate(lines_all, 1):
        h = _HEAD.match(line)
        if h and len(h.group(1)) >= min_level:
            if cur:
                sections.append(cur)
            cur = (h.group(2), [], no)
        elif h and cur is None:
            continue
        elif cur is not None:
            cur[1].append(line)
    if cur:
        sections.append(cur)
    if not sections:                                   # no headings: blank-line separated blocks, first line = title
        for block in re.split(r"\n\s*\n", text.strip()):
            lines = [l for l in block.split("\n") if l.strip()]
            if lines:
                sections.append((lines[0].strip(), lines[1:], 0))
        if sections:
            warnings.append("No headings found; treated each blank-line separated block as one requirement (first line = title).")
    items: list[RequirementItem] = []
    for title, body, line_no in sections:
        title = re.sub(r"(?i)^\s*(REQ[-\s]?\d*|requirement|user story)\s*[:\-–]\s*", "", title).strip()
        desc: list[str] = []
        acs: list[str] = []
        notes, prio, in_ac = "", "", False
        for line in body:
            if not line.strip():
                continue
            if _AC_MARK.match(line):
                in_ac = True
                continue
            kv = _KV.match(line)
            if kv and not in_ac:
                k, v = kv.group(1).lower(), kv.group(2).strip()
                if k == "priority":
                    prio = v
                elif k.startswith("note"):
                    notes = v
                else:
                    desc.append(v)
                continue
            b = _BULLET.match(line)
            if in_ac and b:
                acs.append(b.group(1).strip())
            elif in_ac and acs:
                acs[-1] += " " + line.strip()       # wrapped AC line
            elif b and re.match(r"(?i)^(given|when|then|the system|user|it)\b", b.group(1)):
                acs.append(b.group(1).strip())
            else:
                desc.append(line.strip())
        if not title:
            continue
        items.append(RequirementItem(title=title[:200], description=" ".join(desc).strip(), priority=_prio(prio), notes=notes,
                                     acceptance_criteria=acs, location=f"{location_prefix}{'line ' + str(line_no) if line_no else 'block'}".strip()))
    return items, warnings


# ------------------------------------------------------------------------------------------ DOCX / PDF
def parse_docx(data: bytes) -> tuple[list[RequirementItem], list[str]]:
    from docx import Document
    doc = Document(io.BytesIO(data))
    lines: list[str] = []
    for para in doc.paragraphs:
        txt = para.text.strip()
        if not txt:
            continue
        style = (para.style.name if para.style is not None else "") or ""
        if style.lower().startswith("heading") or style.lower() == "title":
            lines.append(f"## {txt}")
        elif "list" in style.lower():
            lines.append(f"- {txt}")
        else:
            lines.append(txt)
    for table in doc.tables:                      # simple tables: first row = header, treated like CSV
        rows = [[c.text.strip() for c in r.cells] for r in table.rows]
        if rows:
            items, _ = parse_rows(rows[0], rows[1:], "docx table ")
            if items:
                lines.append("")
                for it in items:
                    lines.append(f"## {it.title}")
                    lines.append(f"Priority: {it.priority.value}")
                    lines.append(it.description)
                    lines.append("Acceptance Criteria:")
                    lines.extend(f"- {a}" for a in it.acceptance_criteria)
    return parse_text("\n".join(lines), "docx ")


def parse_pdf(data: bytes) -> tuple[list[RequirementItem], list[str]]:
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    pages = [(i + 1, (p.extract_text() or "").strip()) for i, p in enumerate(reader.pages)]
    if not any(t for _, t in pages):
        raise UnsupportedInput("This PDF has no extractable text (it looks scanned). OCR is not supported in this version - "
                               "please provide the requirements as text, Markdown or DOCX.")
    items: list[RequirementItem] = []
    warns: list[str] = ["PDF text extraction can lose structure; review the extracted records carefully."]
    for no, text in pages:
        got, w = parse_text(text, f"pdf page {no}, ")
        items.extend(got)
        warns.extend(w)
    return items, warns


# ------------------------------------------------------------------------------------------ tabular
_COLS = {"title": ("title", "name", "requirement", "summary", "story title"), "id": ("id", "req id", "requirement id", "key"),
         "description": ("description", "story", "user story", "details", "requirement text"),
         "priority": ("priority", "prio"), "notes": ("notes", "note", "comments"),
         "ac": ("acceptance criteria", "acceptance criterion", "acs", "ac", "criteria")}


def _col(headers: list[str], kind: str) -> int | None:
    for i, h in enumerate(headers):
        if h.strip().lower() in _COLS[kind]:
            return i
    return None


def _split_ac(cell: str) -> list[str]:
    parts = re.split(r"\n|;|\|", cell or "")
    return [re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", p).strip() for p in parts if p.strip()]


def parse_rows(header: list[str], rows: list[list[str]], loc: str) -> tuple[list[RequirementItem], list[str]]:
    ti, ii, di, pi, ni, ai = (_col(header, k) for k in ("title", "id", "description", "priority", "notes", "ac"))
    if ti is None and di is None:
        raise UnsupportedInput(f"{loc}: could not find a title/description column. Found columns: {header}. See templates/requirements_template.md.")
    grouped: dict[str, RequirementItem] = {}
    warns: list[str] = []
    for n, row in enumerate(rows, 2):
        def g(i):
            return (row[i] if i is not None and i < len(row) and row[i] is not None else "")
        title = str(g(ti) or g(di)).strip()
        if not title:
            continue
        key = str(g(ii)).strip() or title
        it = grouped.get(key)
        if it is None:
            it = grouped[key] = RequirementItem(title=title[:200], description=str(g(di)).strip() if ti is not None else "",
                                                priority=_prio(str(g(pi))), notes=str(g(ni)).strip(), location=f"{loc}row {n}")
        it.acceptance_criteria.extend(_split_ac(str(g(ai))))
    if not grouped:
        warns.append(f"{loc}no data rows found.")
    return list(grouped.values()), warns


def parse_csv(data: bytes) -> tuple[list[RequirementItem], list[str]]:
    text = data.decode("utf-8-sig", errors="replace")
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        return [], ["The CSV file is empty."]
    return parse_rows(rows[0], rows[1:], "csv ")


def parse_xlsx(data: bytes) -> tuple[list[RequirementItem], list[str]]:
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    items: list[RequirementItem] = []
    warns: list[str] = []
    for ws in wb.worksheets:
        rows = [["" if c is None else str(c) for c in r] for r in ws.iter_rows(values_only=True)]
        if not rows:
            continue
        try:
            got, w = parse_rows(rows[0], rows[1:], f"sheet '{ws.title}' ")
        except UnsupportedInput as e:
            warns.append(str(e))
            continue
        items.extend(got)
        warns.extend(w)
    return items, warns


# ------------------------------------------------------------------------------------------ JSON / YAML / OpenAPI
def _deref(doc: dict, node) -> dict:
    if isinstance(node, dict) and "$ref" in node:
        cur = doc
        for part in str(node["$ref"]).lstrip("#/").split("/"):
            cur = cur.get(part, {}) if isinstance(cur, dict) else {}
        return cur if isinstance(cur, dict) else {}
    return node if isinstance(node, dict) else {}


def _fields(doc: dict, schema) -> list[str]:
    s = _deref(doc, schema)
    required = set(s.get("required") or [])
    return [f"{k}{'*' if k in required else ''}" for k in list((s.get("properties") or {}))[:12]]


def _shape(doc: dict, schema, depth: int = 0) -> str:
    """Compact response shape: 'Project' / '[Task]' / '{items: [Project], page, per_page, total, total_pages}'."""
    ref = schema.get("$ref", "") if isinstance(schema, dict) else ""
    s = _deref(doc, schema)
    name = ref.rsplit("/", 1)[-1] if ref else ""
    if s.get("type") == "array" or "items" in s and s.get("type") != "object" and not s.get("properties"):
        return "[" + (_shape(doc, s.get("items", {}), depth + 1) or "?") + "]"
    props = {k: v for k, v in (s.get("properties") or {}).items() if k != "$schema"}
    lists = {k: v for k, v in props.items() if _deref(doc, v).get("type") == "array"}
    if depth == 0 and lists and len(props) <= 8:           # an envelope (pagination etc.): spell the keys out
        parts = [f"{k}: {_shape(doc, v, depth + 1)}" if k in lists else k for k, v in props.items()]
        return "{" + ", ".join(parts) + "}"
    if name:
        return name
    return "{" + ", ".join(list(props)[:8]) + "}" if props else ""


def _returns(doc: dict, op: dict) -> str:
    for code, resp in sorted((op.get("responses") or {}).items()):
        if not str(code).startswith("2"):
            continue
        for _ctype, c in (_deref(doc, resp).get("content") or {}).items():
            shape = _shape(doc, (c or {}).get("schema", {}))
            return f"{code} -> {shape}" if shape else ""
    return ""


def summarize_openapi(doc: dict, limit: int = 400, max_chars: int = 60000) -> str:
    """Compact, grounding-oriented summary: method, path, summary, path/query params (* = required), request-body fields, response codes
    and the success response SHAPE (so tests read list envelopes such as {items: [...]} correctly instead of guessing)."""
    lines = [f"OpenAPI {doc.get('openapi') or doc.get('swagger')}: {doc.get('info', {}).get('title', '')} v{doc.get('info', {}).get('version', '')}"]
    servers = [s.get("url", "") for s in doc.get("servers", []) if isinstance(s, dict)]
    if servers:
        lines.append("Servers listed in the spec (context only - NEVER called automatically): " + ", ".join(servers[:5]))
    schemes = list((doc.get("components", {}).get("securitySchemes") or doc.get("securityDefinitions") or {}).keys())
    if schemes:
        lines.append("Security schemes: " + ", ".join(schemes[:6]))
    n, size = 0, sum(len(l) for l in lines)
    for path, ops in (doc.get("paths") or {}).items():
        if not isinstance(ops, dict):
            continue
        shared = ops.get("parameters", []) if isinstance(ops.get("parameters"), list) else []
        for method, op in ops.items():
            if method.lower() not in ("get", "post", "put", "patch", "delete") or not isinstance(op, dict):
                continue
            n += 1
            params = [_deref(doc, x) for x in shared + (op.get("parameters") or [])]
            plist = [f"{x.get('name')}{'*' if x.get('required') else ''}({x.get('in')})" for x in params if x.get("name") and x.get("in") != "body"]
            body: list[str] = []
            rb = _deref(doc, op.get("requestBody"))
            for _ctype, c in (rb.get("content") or {}).items():
                body = _fields(doc, (c or {}).get("schema", {}))
                break
            for x in params:
                if x.get("in") == "body":
                    body = _fields(doc, x.get("schema", {}))
            codes = ",".join(sorted((op.get("responses") or {}).keys()))
            line = f"- {method.upper()} {path} - {op.get('summary', op.get('operationId', ''))} [responses: {codes}]"
            line += (f" params: {', '.join(plist)}" if plist else "") + (f" body: {', '.join(body)}" if body else "")
            ret = _returns(doc, op)
            line += f" returns: {ret}" if ret else ""
            size += len(line)
            if n > limit or size > max_chars:
                lines.append(f"... truncated after {n - 1} operations")
                return "\n".join(lines)
            lines.append(line)
    return "\n".join(lines)


def _items_from_struct(obj) -> list[RequirementItem]:
    reqs = obj.get("requirements", obj.get("user_stories", obj.get("stories"))) if isinstance(obj, dict) else obj
    if not isinstance(reqs, list):
        raise UnsupportedInput("Expected a list of requirements (or an object with a 'requirements' list).")
    out = []
    for i, r in enumerate(reqs, 1):
        if not isinstance(r, dict):
            continue
        acs = r.get("acceptance_criteria", r.get("acs", r.get("criteria", [])))
        acs = [a.get("text", "") if isinstance(a, dict) else str(a) for a in (acs if isinstance(acs, list) else [acs])]
        title = str(r.get("title") or r.get("name") or r.get("summary") or r.get("description") or "").strip()
        if not title:
            continue
        out.append(RequirementItem(title=title[:200], description=str(r.get("description") or r.get("story") or ""),
                                   priority=_prio(str(r.get("priority", ""))), notes=str(r.get("notes", "")),
                                   acceptance_criteria=[a for a in acs if a.strip()], location=f"item {i}"))
    return out


def parse_struct(data: bytes, is_yaml: bool) -> tuple[list[RequirementItem], str, list[str]]:
    text = data.decode("utf-8-sig", errors="replace")
    try:
        obj = yaml.safe_load(text) if is_yaml else json.loads(text)       # safe_load only: no object construction
    except (yaml.YAMLError, json.JSONDecodeError) as e:
        raise UnsupportedInput(f"Could not parse the file: {e}") from e
    if isinstance(obj, dict) and ("openapi" in obj or "swagger" in obj):
        return [], summarize_openapi(obj), ["OpenAPI document imported as API context only (no requirements extracted)."]
    return _items_from_struct(obj), "", []


# ------------------------------------------------------------------------------------------ entry point
def parse_file(filename: str, data: bytes) -> ParseResult:
    ext = "." + filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
    if ext not in SUPPORTED:
        raise UnsupportedInput(f"Unsupported file type '{ext or filename}'. Supported: {', '.join(SUPPORTED)}.")
    if len(data) > MAX_BYTES:
        raise UnsupportedInput(f"File is larger than {MAX_BYTES // 1_000_000} MB.")
    src = SourceRef(filename=filename, file_hash=hashlib.sha256(data).hexdigest(),
                    imported_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    openapi, warnings = "", []
    if ext in (".md", ".markdown", ".txt"):
        items, warnings = parse_text(data.decode("utf-8-sig", errors="replace"), "")
    elif ext == ".docx":
        items, warnings = parse_docx(data)
    elif ext == ".pdf":
        items, warnings = parse_pdf(data)
    elif ext == ".csv":
        items, warnings = parse_csv(data)
    elif ext == ".xlsx":
        items, warnings = parse_xlsx(data)
    else:
        items, openapi, warnings = parse_struct(data, ext in (".yaml", ".yml"))
    if len(items) > MAX_ITEMS:
        warnings.append(f"Only the first {MAX_ITEMS} requirements were kept.")
        items = items[:MAX_ITEMS]
    blob = json.dumps([i.model_dump(mode="json") for i in items]) + openapi
    if _INJECTION.search(blob):
        warnings.append("The file contains text that looks like instructions to an AI. It is treated as plain data and will not be obeyed.")
    if not items and not openapi:
        warnings.append("No requirements were extracted. See templates/requirements_template.md for a supported layout.")
    return ParseResult(items=items, openapi_summary=openapi, warnings=warnings, source=src)
