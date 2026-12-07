from __future__ import annotations

import html
import re
from html.parser import HTMLParser

PLACEHOLDER_SNIPPETS = (
    "descrever o problema ou resultado esperado",
    "descrever o que acontece atualmente",
    "descrever o comportamento esperado",
    "explicar a causa conhecida",
    "descrever a abordagem técnica aprovada",
    "item incluído",
    "item explicitamente fora da entrega",
    "informações necessárias para reprodução",
    "critério funcional 1",
    "critério funcional 2",
)


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"br", "p", "div", "li", "h1", "h2", "h3", "tr"}:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        self._chunks.append(data)

    def text(self) -> str:
        raw = "".join(self._chunks)
        raw = re.sub(r"[ \t]+", " ", raw)
        raw = re.sub(r"\n{3,}", "\n\n", raw)
        return raw.strip()


def html_to_plain(value: str | None) -> str:
    raw = (value or "").strip()
    if not raw:
        return ""
    parser = _TextExtractor()
    try:
        parser.feed(raw)
        parser.close()
        return parser.text()
    except Exception:
        stripped = re.sub(r"<[^>]+>", " ", raw)
        return html.unescape(re.sub(r"\s+", " ", stripped)).strip()


def is_placeholder(value: str | None) -> bool:
    text = html_to_plain(value).strip().lower()
    if not text:
        return True
    if text in {":", "-", "☐"}:
        return True
    labels_only = re.sub(
        r"(nome|organização/área|canal de entrada|data da solicitação|"
        r"pessoas ou clientes afetados|processo afetado|existe contorno|"
        r"frequência|consequência|links|screenshots|vídeos|logs|documentos|"
        r"responsável pela comunicação|sla|prazo solicitado|próxima atualização|"
        r"dependências|riscos|bloqueios|plano de rollback|ambiente|responsável|"
        r"como testar|dados necessários|pr|pipeline|deploy|logs/dashboard|"
        r"homologação|validação em produção|relação)\s*:?",
        "",
        text,
        flags=re.I,
    )
    labels_only = re.sub(r"[\s:☐•\-\*]+", "", labels_only)
    if not labels_only:
        return True
    return any(snippet in text for snippet in PLACEHOLDER_SNIPPETS)


def parse_h2_sections(description_html: str | None) -> dict[str, str]:
    raw = description_html or ""
    parts = re.split(r"<h2[^>]*>", raw, flags=re.I)
    sections: dict[str, str] = {}
    for part in parts[1:]:
        title_html, sep, rest = part.partition("</h2>")
        if not sep:
            continue
        title = html_to_plain(title_html).strip().lower()
        if title:
            sections[title] = rest.strip()
    return sections


def section_html(sections: dict[str, str], *names: str) -> str | None:
    for name in names:
        content = sections.get(name.lower())
        if content and not is_placeholder(content):
            return content
    return None


_INLINE_RE = re.compile(
    r"\[([^\]\n]+)\]\(([^)\s]+)\)"
    r"|`([^`\n]+)`"
    r"|\*\*([^*\n]+)\*\*"
    r"|__([^_\n]+)__"
    r"|(?<!\*)\*([^*\n]+)\*(?!\*)"
    r"|(?<!_)_([^_\n]+)_(?!_)"
)
_UL_RE = re.compile(r"^\s*[-*]\s+(.*\S)\s*$")
_OL_RE = re.compile(r"^\s*\d+\.\s+(.*\S)\s*$")
_HEADING_RE = re.compile(r"^(#{1,3})\s+(.*\S)\s*$")


def _safe_href(url: str) -> str | None:
    cleaned = url.strip()
    lowered = cleaned.lower()
    if lowered.startswith(("http://", "https://", "mailto:")):
        return cleaned
    if cleaned.startswith("/") and not cleaned.startswith("//"):
        return cleaned
    return None


def _inline(raw: str) -> str:
    parts: list[str] = []
    pos = 0
    for match in _INLINE_RE.finditer(raw):
        parts.append(html.escape(raw[pos : match.start()]))
        if match.group(1) is not None:
            href = _safe_href(match.group(2))
            if href is None:
                parts.append(html.escape(match.group(0)))
            else:
                parts.append(
                    f'<a href="{html.escape(href, quote=True)}">{html.escape(match.group(1))}</a>'
                )
        elif match.group(3) is not None:
            parts.append(f"<code>{html.escape(match.group(3))}</code>")
        elif match.group(4) is not None:
            parts.append(f"<strong>{html.escape(match.group(4))}</strong>")
        elif match.group(5) is not None:
            parts.append(f"<strong>{html.escape(match.group(5))}</strong>")
        elif match.group(6) is not None:
            parts.append(f"<em>{html.escape(match.group(6))}</em>")
        else:
            parts.append(f"<em>{html.escape(match.group(7) or '')}</em>")
        pos = match.end()
    parts.append(html.escape(raw[pos:]))
    return "".join(parts)


def _inline_breaks(raw: str) -> str:
    return "<br>".join(_inline(line) for line in raw.split("\n"))


def _classify_text_block(text: str) -> tuple[str, object]:
    lines = text.split("\n")
    if len(lines) == 1:
        heading = _HEADING_RE.match(lines[0])
        if heading:
            return "heading", (len(heading.group(1)), heading.group(2).strip())
    if all(_UL_RE.match(line) for line in lines):
        return "ul", [match.group(1).strip() for match in (_UL_RE.match(line) for line in lines) if match]
    if all(_OL_RE.match(line) for line in lines):
        return "ol", [match.group(1).strip() for match in (_OL_RE.match(line) for line in lines) if match]
    return "paragraph", text


def _markdown_blocks(raw: str) -> list[tuple[str, object]]:
    lines = raw.split("\n")
    blocks: list[tuple[str, object]] = []
    paragraph: list[str] = []

    def flush_paragraph() -> None:
        nonlocal paragraph
        text = "\n".join(paragraph).strip("\n")
        paragraph = []
        if text.strip():
            blocks.append(_classify_text_block(text))

    index = 0
    while index < len(lines):
        line = lines[index]
        if line.startswith("```"):
            flush_paragraph()
            index += 1
            code_lines: list[str] = []
            while index < len(lines) and not lines[index].startswith("```"):
                code_lines.append(lines[index])
                index += 1
            if index < len(lines) and lines[index].startswith("```"):
                index += 1
            blocks.append(("code", "\n".join(code_lines)))
            continue
        if not line.strip():
            flush_paragraph()
            index += 1
            continue
        paragraph.append(line)
        index += 1
    flush_paragraph()
    return blocks


def markdown_to_html(value: str | None) -> str:
    """Converte texto ou markdown simples em HTML para comentários do Plane.

    Escapa HTML cru. Suporta parágrafos, quebra de linha, **negrito**, *itálico*,
    `código`, listas, títulos (# a ###), links http(s)/mailto e blocos cercados.
    """
    raw = (value or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw:
        return ""
    parts: list[str] = []
    for kind, content in _markdown_blocks(raw):
        if kind == "code":
            parts.append(f"<pre><code>{html.escape(str(content))}</code></pre>")
        elif kind == "heading" and isinstance(content, tuple):
            level, text = content
            parts.append(f"<h{level}>{_inline(str(text))}</h{level}>")
        elif kind in {"ul", "ol"} and isinstance(content, list):
            items = "".join(f"<li>{_inline(str(item))}</li>" for item in content)
            parts.append(f"<{kind}>{items}</{kind}>")
        else:
            parts.append(f"<p>{_inline_breaks(str(content))}</p>")
    return "".join(parts)


def plain_to_html(text: str | None) -> str:
    raw = (text or "").strip()
    if not raw:
        return "<p></p>"
    parts: list[str] = []
    for block in raw.split("\n\n"):
        block = block.strip()
        if not block:
            continue
        escaped = html.escape(block).replace("\n", "<br>")
        parts.append(f"<p>{escaped}</p>")
    return "".join(parts) or "<p></p>"


def as_html(value: str | None) -> str | None:
    raw = (value or "").strip()
    if not raw or is_placeholder(raw):
        return None
    if re.search(r"<[a-z][\s\S]*>", raw, flags=re.I):
        raw = html_to_plain(raw)
    return plain_to_html(raw)
