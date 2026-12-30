"""Compile the supported Markdown subset locally into Feishu nested blocks."""
import re
import unicodedata
from urllib.parse import quote

INLINE = re.compile(r"\*\*([^*]+)\*\*|`([^`]+)`|\[([^\]]+)\]\((https?://[^\s)]+)\)")
LANG = {"py": 49, "python": 49, "js": 30, "javascript": 30, "bash": 7, "sh": 60,
        "json": 28, "sql": 56, "go": 22, "ts": 63, "nginx": 40}


def elements(text):
    runs = []

    def append(content, **style):
        run = {"content": content}
        if style:
            run["text_element_style"] = style
        runs.append({"text_run": run})

    start = 0
    for match in INLINE.finditer(text):
        if match.start() > start:
            append(text[start:match.start()])
        bold, code, label, url = match.groups()
        if bold:
            append(bold, bold=True)
        elif code:
            append(code, inline_code=True)
        else:
            append(label, link={"url": quote(url, safe="")})
        start = match.end()
    if start < len(text) or not runs:
        append(text[start:])
    return runs


def paragraph(line):
    prefix = re.match(r"^(#{1,9}|[-+*]|\d+[.)]|>)\s+(.+)$", line)
    typ, key = 2, "text"
    if prefix:
        marker, line = prefix.groups()
        if marker.startswith("#"):
            typ, key = 2 + len(marker), "heading" + str(len(marker))
        elif marker == ">":
            typ, key = 15, "quote"
        elif marker[0].isdigit():
            typ, key = 13, "ordered"
        else:
            typ, key = 12, "bullet"
    return {"block_type": typ, key: {"elements": elements(line)}}


def cells(row):
    return [s.strip().replace(r"\|", "|") for s in re.split(r"(?<!\\)\|", row[1:-1])]


def column_widths(rows):
    """Distribute the desktop page width by visible content, ignoring link targets."""
    def units(cell):
        label = "".join(run["text_run"]["content"] for run in elements(cell))
        return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
                   for ch in label if not unicodedata.combining(ch))

    n = len(rows[0])
    if n == 1:
        return [816]
    weights = [max(6, min(72, max(map(units, col)))) for col in zip(*rows)]
    if n == 2 and weights[1] >= weights[0] * 1.5:
        label = min(312, max(200, 8 * weights[0] + 32))
        return [label, 816 - label]
    minimum = 200 if n == 2 else (128 if n == 3 else 96)
    remaining = max(0, 816 - n * minimum)
    widths = [minimum + remaining * weight // sum(weights) for weight in weights]
    widths[weights.index(max(weights))] += max(0, 816 - sum(widths))
    return widths


def table(rows):
    width = len(rows[0])
    if width > 100 or any(len(row) != width for row in rows):
        raise ValueError("表格列数不一致或超过 100 列")
    props = {"row_size": len(rows), "column_size": width, "header_row": True,
             "column_width": column_widths(rows)}
    head = {"block_type": 31, "table": {"property": props}, "children": []}
    group = [head]
    for row in rows:
        for text in row:
            cell = "c" + str(len(group))
            head["children"].append(cell)
            group.extend([{"block_id": cell, "block_type": 32, "table_cell": {},
                           "children": [cell + "t"]},
                          {"block_id": cell + "t", "block_type": 2,
                           "text": {"elements": elements(text)}}])
    return group


def groups(content):
    lines = content.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        i += 1
        if not line:
            continue
        if line.startswith("```"):
            start = i
            while i < len(lines) and lines[i].strip() != "```":
                i += 1
            if i == len(lines):
                raise ValueError("代码块没有闭合")
            code = "\n".join(lines[start:i])
            i += 1
            yield [{"block_type": 14, "code": {
                "style": {"language": LANG.get(line[3:].strip().lower(), 1)},
                "elements": [{"text_run": {"content": code}}]}}]
        elif (line.startswith("|") and line.endswith("|") and i < len(lines)
              and re.fullmatch(r"\|(?:\s*:?-{3,}:?\s*\|)+", lines[i].strip())):
            rows = [cells(line)]
            i += 1
            while i < len(lines) and re.fullmatch(r"\|.*\|", lines[i].strip()):
                rows.append(cells(lines[i].strip()))
                i += 1
            yield table(rows)
        else:
            yield [paragraph(line)]


def compile_body(content):
    result, roots, blocks = [], [], []
    for n, group in enumerate(groups(content)):
        if len(group) > 1000:
            raise ValueError("请将大表格拆分为每张不超过 499 个单元格")
        if len(blocks) + len(group) > 1000:
            result.append({"children_id": roots, "descendants": blocks, "index": -1})
            roots, blocks = [], []
        prefix = f"b{n}_"
        for block in group:
            block["block_id"] = prefix + block.get("block_id", "root")
            block["children"] = [prefix + child for child in block.get("children", [])]
        roots.append(group[0]["block_id"])
        blocks.extend(group)
    if not blocks:
        raise ValueError("正文为空")
    result.append({"children_id": roots, "descendants": blocks, "index": -1})
    return result
