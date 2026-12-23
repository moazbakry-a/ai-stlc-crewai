"""Requirement file parsers. Uploaded content is UNTRUSTED DATA: it is parsed into records, never executed or obeyed."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import zipfile
from datetime import datetime, timezone

import yaml
from pydantic import BaseModel, Field

from ...domain.models import SourceRef
from .criteria import criteria_from, split_mark
from .fields import AC, DESC, DONE, NOTES, PRIO, TITLE, RequirementItem, UnsupportedInput, clean_title, column_of, known_priority, norm_label, priority_of, story_title
from .layout import Reading, read_text
from .markup import html_to_text, read_feature
from .tables import find_header, rows_to_items

MAX_BYTES = 2_000_000
MAX_ITEMS = 500
MAX_UNPACKED_BYTES = 100_000_000             # .docx/.xlsx are zip archives: a small file can unpack to gigabytes
SUPPORTED = (".md", ".markdown", ".txt", ".docx", ".pdf", ".html", ".htm", ".csv", ".tsv", ".xlsx", ".json", ".yaml", ".yml", ".feature")
TEXT_TYPES = (".md", ".markdown", ".txt", ".docx", ".pdf", ".html", ".htm")
_INJECTION = re.compile(r"(?i)(ignore (all |any )?(previous|prior|above) instructions|disregard (the )?(system|previous)|you are now|reveal (your|the) (system )?prompt)")


class ParseResult(BaseModel):
    items: list[RequirementItem] = Field(default_factory=list)
    openapi_summary: str = ""
    warnings: list[str] = Field(default_factory=list)
    skipped: list[str] = Field(default_factory=list)       # text that was not taken as a requirement
    text: str = ""                                         # what the file says, for reading it with AI ("" for an API description)
    source: SourceRef

    @property
    def doubtful(self) -> bool:
        """The rules may have misread the file: nothing found, or many requirements without a single criterion."""
        bare = sum(not i.acceptance_criteria for i in self.items)
        return not self.openapi_summary and (not self.items or bare * 3 >= len(self.items) or any("No headings found" in w for w in self.warnings))


def _clean(text: str) -> str:
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text).replace("\r\n", "\n").replace("\r", "\n")


def _decode(data: bytes) -> str:
    """UTF-8, UTF-16 with a byte-order mark (Excel's 'Unicode text'), or else the usual Windows encoding."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return _clean(data.decode("utf-16", errors="replace"))
    try:
        return _clean(data.decode("utf-8-sig"))
    except UnicodeDecodeError:
        return _clean(data.decode("cp1252", errors="replace"))


# ------------------------------------------------------------------------------------------ DOCX / PDF
def docx_text(data: bytes) -> str:
    """The document in reading order (tables stay where they are), as text that keeps headings, lists, emphasis and tables."""
    from docx import Document
    from docx.table import Table
    lines: list[str] = []
    for block in Document(io.BytesIO(data)).iter_inner_content():
        if isinstance(block, Table):
            rows = []
            for row in block.rows:
                cells, seen = [], set()
                for c in row.cells:                       # a merged cell is returned once per column it spans
                    cells.append("" if id(c._tc) in seen else "<br>".join(l.strip() for l in c.text.split("\n") if l.strip()).replace("|", "\\|"))
                    seen.add(id(c._tc))
                rows.append("| " + " | ".join(cells) + " |")
            lines += ["", *rows, *(["|---|"] if len(rows) == 1 else []), ""]
            continue
        txt = block.text.strip()
        if not txt:
            continue
        style = ((block.style.name if block.style is not None else "") or "").lower()
        props = block._p.pPr.numPr if block._p.pPr is not None else None
        if style == "title":
            lines.append(f"# {txt}")
        elif style.startswith("heading"):
            level = int(style[-1]) if style[-1].isdigit() else 1
            lines.append(f"{'#' * min(6, level + 1)} {' '.join(txt.split())}")
        elif "list" in style or props is not None:
            depth = props.ilvl.val if props is not None and props.ilvl is not None else int(style[-1]) - 1 if style[-1:].isdigit() else 0
            lines.append(f"{'  ' * depth}- {' '.join(txt.split())}")
        else:
            runs = [r for r in block.runs if r.text.strip()]
            bold = runs and all(r.bold for r in runs) and "\n" not in txt
            lines += ["", f"**{txt}**" if bold else txt]
    return "\n".join(lines)


_PAGE_NO = re.compile(r"(?i)^\s*(?:page\s*)?\d+(?:\s*(?:/|of)\s*\d+)?\s*$")


def _page_furniture(pages: list[list[str]]) -> set[str]:
    """Header/footer lines: the same first or last line (page number aside) on most pages. They would end up inside a requirement."""
    seen: dict[str, int] = {}
    for lines in pages:
        for l in {re.sub(r"\d+", "#", x) for x in (lines[0], lines[-1])} if len(lines) > 1 else set():
            seen[l] = seen.get(l, 0) + 1
    return {l for l, n in seen.items() if n >= max(2, 0.6 * len(pages)) and not re.match(r"^\s*#{1,4}\s", l) and not split_mark(l)[0]}


def pdf_pages(data: bytes) -> list[tuple[int, list[str]]]:
    """[(page number, lines)] without page numbers and repeated headers and footers."""
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(""):
        raise UnsupportedInput("This PDF is password-protected. Save a copy without the password and import that.")
    pages = [(i + 1, _clean((p.extract_text() or "").replace("\x7f", "•")).strip())       # some fonts report their bullet as this control character
             for i, p in enumerate(reader.pages)]
    if not any(t for _, t in pages):
        raise UnsupportedInput("This PDF has no extractable text (it looks scanned). OCR is not supported in this version - "
                               "please provide the requirements as text, Markdown or DOCX.")
    by_page = [[l for l in text.split("\n") if l.strip() and not _PAGE_NO.match(l)] for _, text in pages]
    furniture = _page_furniture([p for p in by_page if p])
    return [(no, [l for l in lines if re.sub(r"\d+", "#", l) not in furniture]) for (no, _), lines in zip(pages, by_page, strict=True)]


def parse_pdf(data: bytes) -> tuple[Reading, str]:
    pages = pdf_pages(data)
    text = "\n".join(l for _, lines in pages for l in lines)
    page_of = [no for no, lines in pages for _ in lines]
    out = read_text(text)                                 # as ONE text: a requirement may continue on the next page
    if out.guessed:                                       # nothing marks a requirement: one per page, as a last resort
        out = Reading()
        for no, lines in pages:
            got = read_text("\n".join(lines))
            for it in got.items:
                it.location = f"pdf page {no}"
            out.items += got.items
            out.warnings += [w for w in got.warnings if w not in out.warnings]
    else:
        for it in out.items:
            if mt := re.fullmatch(r"line (\d+)", it.location):
                it.location = f"pdf page {page_of[int(mt.group(1)) - 1]}"
    out.warnings.insert(0, "PDF text extraction can lose structure; review the extracted records carefully.")
    return out, text


# ------------------------------------------------------------------------------------------ tabular
def parse_csv(data: bytes, delimiters: str = ",;\t|") -> tuple[list[RequirementItem], list[str]]:
    text = _decode(data)
    if not text.strip():
        return [], ["The CSV file is empty."]
    best: list[list[str]] = []
    score = -1
    for d in delimiters:                                  # the right delimiter is the one that reveals the most known columns
        rows = list(csv.reader(io.StringIO(text), delimiter=d))
        found = find_header(rows)
        if (n := len(set(found[1].values())) if found else 0) > score:
            best, score = rows, n
    items, warns, _ = rows_to_items(best, "csv ")
    return items, warns


def xlsx_text(data: bytes) -> str:
    from openpyxl import load_workbook
    out: list[str] = []
    for ws in load_workbook(io.BytesIO(data), read_only=True, data_only=True).worksheets:
        out.append(f"Sheet {ws.title}")
        out += [" | ".join(str(c) for c in r if c is not None) for r in ws.iter_rows(values_only=True) if any(c is not None for c in r)]
    return _clean("\n".join(out))


def parse_xlsx(data: bytes) -> tuple[list[RequirementItem], list[str]]:
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    items: list[RequirementItem] = []
    warns: list[str] = []
    for ws in wb.worksheets:
        rows = [["" if c is None else _clean(str(c)) for c in r] for r in ws.iter_rows(values_only=True)]
        if not any(any(r) for r in rows):
            continue
        try:
            got, w, _ = rows_to_items(rows, f"sheet '{ws.title}' ")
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
        for c in (_deref(doc, resp).get("content") or {}).values():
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
            for c in (rb.get("content") or {}).values():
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


_GROUPS = {"requirements", "functional requirements", "non functional requirements", "user stories", "stories", "features", "epics", "items", "issues", "children", "backlog", "use cases",
           "sub requirements", "subrequirements", "data", "records", "results"}
_MAX_NODES = 20_000                                       # YAML aliases can make a small file unfold without end


def _struct_text(v, depth: int = 0) -> str:
    """The text of a data field: plain, {'name': 'High'}, a list of paragraphs, or a Jira document. An empty field (None) stays empty."""
    if v is None or depth > 12:
        return ""
    if isinstance(v, list):
        return "\n".join(filter(None, (_struct_text(x, depth + 1) for x in v)))
    if isinstance(v, dict):
        kind, inner = v.get("type"), v.get("content")
        if isinstance(inner, list) and isinstance(kind, str):
            parts = [_struct_text(x, depth + 1) for x in inner]
            if kind == "heading":
                return "## " + "".join(parts) if "criteri" not in "".join(parts).lower() else "".join(parts) + ":"
            return "- " + " ".join(parts) if kind == "listItem" else "".join(parts) if kind == "paragraph" else "\n".join(parts)
        return next((_struct_text(v[k], depth + 1) for k in ("text", "name", "value", "displayName", "description", "title", "content") if v.get(k) is not None), "")
    return str(v)


def _struct_criteria(v) -> list[str]:
    if not isinstance(v, list):
        return criteria_from(_struct_text(v)) if not isinstance(v, dict) or "content" in v else _struct_criteria([v])
    out: list[str] = []
    for a in v[:MAX_ITEMS]:
        if isinstance(a, dict):
            keys = {norm_label(str(k)): x for k, x in a.items()}
            steps = [f"{w.capitalize()} {t}" if not t.lower().startswith(w) else t for w in ("given", "when", "then") if (t := _struct_text(keys.get(w)).replace("\n", ", and "))]
            name = next((t for k in ("scenario", "title", "name", "text", "criterion", "description", "summary") if (t := _struct_text(keys.get(k)))), "")
            more = _struct_text(keys.get("steps")).replace("\n", ", ")
            body = ", ".join(steps) or more
            text = f"{name}: {body}" if name and body else name or body
        else:
            text = _struct_text(a)
        if text.strip():
            out.append(re.sub(r"^\s*[-*•]\s+", "", " ".join(text.split())))
    return out


def _items_from_struct(obj) -> list[RequirementItem]:
    out: list[RequirementItem] = []
    nodes = 0

    def visit(node, name: str = "", depth: int = 0, own: str = "") -> None:
        """`name`: the list this node is in, `own`: the key of this very record, as in {"REQ-1": {...}}."""
        nonlocal nodes
        nodes += 1
        if nodes > _MAX_NODES or depth > 20:
            raise UnsupportedInput("The file is nested too deeply or unfolds to too many entries.")
        if isinstance(node, list):
            for x in node:
                if isinstance(x, str) and x.strip() and name:                 # requirements: ["The system shall ...", ...]
                    title, prio = clean_title(x)
                    out.append(RequirementItem(title=title, description=x if story_title(x) or len(x) > 200 else "", location=f"item {len(out) + 1}", **({"priority": prio} if prio else {})))
                elif isinstance(x, (dict, list)):
                    visit(x, name, depth + 1)
            return
        if not isinstance(node, dict):
            return
        if isinstance(node.get("fields"), dict):                              # Jira: {"key": ..., "fields": {...}}
            node = {**node["fields"], **{k: v for k, v in node.items() if k != "fields"}}
        parts: dict[str, object] = {}
        groups = []
        for k, v in node.items():
            label = norm_label(str(k))
            if label in _GROUPS and isinstance(v, (list, dict)):
                groups.append((label, v))
            elif (kind := column_of(str(k))) and (kind not in parts or label == kind) and v not in (None, "", [], {}):
                parts[kind] = v
        acs = _struct_criteria(parts.get(AC, parts.get(DONE)))
        desc = _struct_text(parts.get(DESC))
        title = _struct_text(parts.get(TITLE)).strip()
        if not acs and (reading := read_text(_clean(f"## {title or 'x'}\n{desc}"))).items and "\n" in desc:      # criteria written inside the description
            acs = [a for i in reading.items for a in i.acceptance_criteria]
            desc = " ".join(i.description for i in reading.items).strip() if acs else desc
        if not title and (acs or desc) and norm_label(own) not in _GROUPS:
            title = own
        if (title or desc) and (acs or not groups) and (acs or desc or len(parts) > 1 or name in _GROUPS or not name):
            shown, tag = clean_title(title or desc)
            out.append(RequirementItem(title=shown or desc[:200], description=" ".join(desc.split()) if title or story_title(desc) or len(desc) > 200 else "",
                                       priority=known_priority(_struct_text(parts.get(PRIO))) or tag or priority_of(""), notes=" ".join(_struct_text(parts.get(NOTES)).split()),
                                       acceptance_criteria=acs, location=f"item {len(out) + 1}"))
        for label, v in groups:
            visit(v, label, depth + 1)
        if not groups and not title and not desc:
            for k, v in node.items():
                if isinstance(v, dict) or isinstance(v, list) and any(isinstance(x, dict) for x in v):
                    visit(v, str(k), depth + 1, own=str(k) if isinstance(v, dict) else "")
    if not isinstance(obj, (list, dict)):
        raise UnsupportedInput("Expected a list of requirements (or an object with a 'requirements' list).")
    visit(obj)
    if not out:
        raise UnsupportedInput("No requirement was found in this file. Expected a list of requirements (or an object with a 'requirements' list) with at least a title each.")
    return out


def parse_struct(data: bytes, is_yaml: bool) -> tuple[list[RequirementItem], str, list[str]]:
    text = _decode(data)
    try:
        obj = yaml.safe_load(text) if is_yaml else json.loads(text)       # safe_load only: no object construction
    except (yaml.YAMLError, json.JSONDecodeError) as e:
        raise UnsupportedInput(f"Could not parse the file: {e}") from e
    if isinstance(obj, dict) and ("openapi" in obj or "swagger" in obj):
        return [], summarize_openapi(obj), ["OpenAPI document imported as API context only (no requirements extracted)."]
    return _items_from_struct(obj), "", []


# ------------------------------------------------------------------------------------------ entry point
def _unpacked_size(data: bytes) -> int:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return sum(i.file_size for i in z.infolist())


def parse_file(filename: str, data: bytes) -> ParseResult:
    """Any problem with the file itself is an UnsupportedInput with a readable message, never a library's own exception."""
    try:
        return _parse_file(filename, data)
    except UnsupportedInput:
        raise
    except Exception as e:      # noqa: BLE001 - each library fails in its own way on a damaged file
        kind = "." + filename.lower().rsplit(".", 1)[-1]
        raise UnsupportedInput(f"Could not read '{filename}': it is damaged or not a real {kind} file ({type(e).__name__}).") from e


def _parse_file(filename: str, data: bytes) -> ParseResult:
    ext = "." + filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
    if ext not in SUPPORTED:
        raise UnsupportedInput(f"Unsupported file type '{ext or filename}'. Supported: {', '.join(SUPPORTED)}.")
    if len(data) > MAX_BYTES:
        raise UnsupportedInput(f"File is larger than {MAX_BYTES // 1_000_000} MB.")
    src = SourceRef(filename=filename, file_hash=hashlib.sha256(data).hexdigest(),
                    imported_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    if ext in (".docx", ".xlsx") and _unpacked_size(data) > MAX_UNPACKED_BYTES:
        raise UnsupportedInput(f"'{filename}' unpacks to more than {MAX_UNPACKED_BYTES // 1_000_000} MB and was not opened.")
    openapi, warnings, skipped, text = "", [], [], ""
    if ext in TEXT_TYPES:
        if ext == ".pdf":
            reading, text = parse_pdf(data)
        else:
            text = _clean(docx_text(data)) if ext == ".docx" else html_to_text(_decode(data)) if ext in (".html", ".htm") else _decode(data)
            reading = read_text(text)
            for it in reading.items:
                it.location = f"docx {it.location}" if ext == ".docx" else it.location
        items, warnings, skipped = reading.items, reading.warnings, reading.skipped
    elif ext == ".feature":
        items = read_feature(_decode(data))
    elif ext in (".csv", ".tsv"):
        text = _decode(data)
        try:
            items, warnings = parse_csv(data, "\t" if ext == ".tsv" else ",;\t|")
        except UnsupportedInput as e:                     # no known column: AI may still make sense of it
            items, warnings = [], [str(e)]
    elif ext == ".xlsx":
        text = xlsx_text(data)
        items, warnings = parse_xlsx(data)
    else:
        items, openapi, warnings = parse_struct(data, ext in (".yaml", ".yml"))
        text = "" if openapi else _decode(data)
    if len(items) > MAX_ITEMS:
        warnings.append(f"Only the first {MAX_ITEMS} requirements were kept.")
        items = items[:MAX_ITEMS]
    blob = json.dumps([i.model_dump(mode="json") for i in items]) + openapi
    if _INJECTION.search(blob):
        warnings.append("The file contains text that looks like instructions to an AI. It is treated as plain data and will not be obeyed.")
    if not items and not openapi:
        warnings.append("No requirements were extracted. See templates/requirements_template.md for layouts that work.")
    return ParseResult(items=items, openapi_summary=openapi, warnings=warnings, skipped=skipped, text=text, source=src)
