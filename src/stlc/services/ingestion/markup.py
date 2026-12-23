"""Web pages and Gherkin feature files."""
from __future__ import annotations

import re
from html.parser import HTMLParser

from .fields import RequirementItem, clean_title

_BLOCKS = {"p", "div", "section", "article", "ul", "ol", "table", "blockquote", "dl", "dt", "dd", "pre", "header", "footer", "main"}


class _Text(HTMLParser):
    """HTML -> the Markdown-like text layout.read_text understands. Scripts, styles and the page head are dropped."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = self.lists = 0
        self.cells: list[str] | None = None
        self.cell: list[str] | None = None

    def _put(self, text: str) -> None:
        (self.out if self.cell is None else self.cell).append(text)

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head", "template", "noscript"):
            self.skip += 1
        elif re.fullmatch(r"h[1-6]", tag) and self.cell is None:
            self._put(f"\n\n{'#' * int(tag[1])} ")
        elif tag in ("ul", "ol"):
            self.lists += 1
            self._put("\n")
        elif tag == "li":
            self._put(f"\n{'  ' * max(0, self.lists - 1)}- ")
        elif tag == "br":
            self._put("\n")
        elif tag == "tr":
            self.cells = []
        elif tag in ("td", "th") and self.cells is not None:
            self.cell = []
        elif tag in ("strong", "b"):
            self._put("**")
        elif tag in _BLOCKS and not self._in_item():
            self._put("\n\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head", "template", "noscript"):
            self.skip = max(0, self.skip - 1)
        elif tag in ("ul", "ol"):
            self.lists = max(0, self.lists - 1)
            self._put("\n")
        elif tag in ("strong", "b"):
            self._put("**")
        elif tag in ("td", "th") and self.cell is not None and self.cells is not None:
            text, self.cell = "".join(self.cell), None
            self.cells.append("<br>".join(" ".join(l.split()).replace("|", "\\|") for l in text.split("\n") if l.strip()))
        elif tag == "tr" and self.cells is not None:
            if self.cells:
                self._put("\n| " + " | ".join(self.cells) + " |")
            self.cells = None
        elif re.fullmatch(r"h[1-6]", tag) or tag in _BLOCKS and not self._in_item():
            self._put("\n\n")

    def _in_item(self) -> bool:                       # <li><p>text</p></li>: the paragraph must not break the bullet
        return self.lists > 0

    def handle_data(self, data):
        if not self.skip:
            self._put(re.sub(r"\s+", " ", data))


def html_to_text(html: str) -> str:
    parser = _Text()
    parser.feed(html)
    parser.close()
    text = "".join(parser.out).replace("****", "")
    text = re.sub(r"\*\*(\s*)([^*\n]*?)(\s*)\*\*", lambda m: f"{m.group(1)}**{m.group(2)}**{m.group(3)}" if m.group(2) else m.group(1), text)
    return re.sub(r"(?m)^ (?=[^ -])", "", re.sub(r"\n{3,}", "\n\n", text))


def read_feature(text: str) -> list[RequirementItem]:
    """Gherkin: a feature is a requirement, each scenario one acceptance criterion."""
    items: list[RequirementItem] = []
    where, title, steps, examples = "", "", [], []
    background: list[str] = []

    def close() -> None:
        nonlocal steps, examples
        if items and where == "scenario" and (steps or title):
            sample = f" (examples: {'; '.join(examples)})" if examples else ""
            items[-1].acceptance_criteria.append((f"{title}: {', '.join(steps)}" if title and steps else title or ", ".join(steps)) + sample)
        elif items and where == "background" and steps:
            background.append(", ".join(steps))
            items[-1].notes = "Background: " + "; ".join(background)
        steps, examples = [], []
    for no, raw in enumerate(text.split("\n"), 1):
        line = raw.strip()
        if not line or line.startswith(("#", "@", '"""', "```")):
            continue
        head = re.match(r"(?i)^(feature|background|scenario outline|scenario template|scenario|example|examples|scenarios|rule)\s*:\s*(.*)$", line)
        if head and head.group(1).lower() in ("examples", "scenarios"):
            continue
        if head:
            close()
            word, name = head.group(1).lower(), head.group(2).strip()
            if word == "feature":
                name, prio = clean_title(name)
                items.append(RequirementItem(title=name or f"Feature {len(items) + 1}", location=f"line {no}", **({"priority": prio} if prio else {})))
                where, background = "feature", []
            elif word == "rule":
                where = "feature"
                if items:
                    items[-1].description = f"{items[-1].description} Rule: {name}".strip()
            else:
                where, title = "background" if word == "background" else "scenario", name
        elif where in ("scenario", "background"):
            (examples if line.startswith("|") else steps).append(line.strip("| ").replace(" | ", ", ") if line.startswith("|") else re.sub(r"^\*\s+", "", line))
        elif where == "feature":
            items[-1].description = f"{items[-1].description} {line}".strip()
    close()
    return items
