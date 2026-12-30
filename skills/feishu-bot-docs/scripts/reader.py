"""Parse Feishu references and turn a pinned document block tree into readable text."""
import re
from urllib.parse import unquote, urlsplit

from blocks import LANG

LANGUAGE = {value: key for key, value in LANG.items()}
MEDIA = {"image": "图片", "file": "附件", "sheet": "电子表格", "bitable": "多维表格",
         "board": "画板", "iframe": "嵌入网页", "mindnote": "思维笔记", "diagram": "图表",
         "synced_block": "同步块", "reference_synced": "同步块", "isv": "小组件"}


def valid_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError("缺少有效的飞书文档 ID")
    return value


def document_source(source):
    value = source.strip()
    if re.fullmatch(r"[A-Za-z0-9_-]+", value):
        return "docx", valid_id(value)
    parts = urlsplit(value)
    match = re.fullmatch(r"/(docx|wiki)/([A-Za-z0-9_-]+)/?", parts.path)
    if (parts.scheme not in ("https", "http") or not match or
            not re.fullmatch(r"(?:[a-zA-Z0-9-]+\.)*feishu\.cn", parts.netloc, re.I)):
        raise ValueError("请提供飞书 /docx/ 链接、文档 ID 或 /wiki/ 文档链接")
    return match.groups()


def _url(value):
    # Feishu encodes a complete URL. Preserve escapes that belong to the URL itself.
    if not value:
        return ""
    url = value if re.match(r"https?://", value, re.I) else unquote(value)
    if not re.match(r"https?://[^\s]+", url, re.I) or any(ord(c) < 32 for c in url):
        return ""
    return url.replace(" ", "%20").replace("(", "%28").replace(")", "%29")


def _fence(text, minimum):
    n = max([minimum] + [len(x) + 1 for x in re.findall(r"\x60+", text)])
    return chr(96) * n


def _inline(elements, markdown, code=False):
    parts = []
    for element in elements:
        ref = ""
        if "text_run" in element:
            run = element["text_run"]
            text = run.get("content", "")
            style = run.get("text_element_style") or {}
            if markdown and text and not code:
                ref = _url((style.get("link") or {}).get("url"))
                if style.get("inline_code"):
                    tick = _fence(text, 1)
                    gap = " " if text.startswith(chr(96)) or text.endswith(chr(96)) else ""
                    text = tick + gap + text + gap + tick
                for attr, tag in (("bold", "**"), ("italic", "*"), ("strikethrough", "~~")):
                    if style.get(attr):
                        text = tag + text + tag
        elif "mention_doc" in element:
            doc = element["mention_doc"]
            text = doc.get("title") or "引用文档"
            ref = _url(doc.get("url")) if markdown else ""
        elif "mention_user" in element:
            text = "@" + (element["mention_user"].get("name") or "用户")
        elif "equation" in element:
            text = element["equation"].get("content") or "［公式］"
            if markdown:
                text = "$" + text + "$"
        elif "reminder" in element:
            text = "［提醒］"
        else:
            text = "［非文本元素］"
        if ref and parts and ref == parts[-1][1]:
            parts[-1][0] += text
        else:
            parts.append([text, ref])
    return "".join("[" + label.replace("]", r"\]") + "](" + url + ")" if url else label
                   for label, url in parts)


def render(document, blocks, markdown=True):
    index = {b["block_id"]: b for b in blocks}
    root = document["document_id"]
    if len(index) != len(blocks) or index.get(root, {}).get("block_type") != 1:
        raise ValueError("文档根块缺失或块 ID 重复，不能确认正文完整")
    seen = set()

    def walk_many(ids):
        lines = []
        counter = 0
        for child in ids:
            seq = index.get(child, {}).get("ordered")
            if seq is None:
                counter = 0
            else:
                explicit = str(seq.get("style", {}).get("sequence", ""))
                counter = int(explicit) if explicit.isdigit() else counter + 1
            lines.append(walk(child, counter))
        return "\n".join(lines)

    def table(block):
        data = block["table"]
        prop = data["property"]
        width = prop["column_size"]
        cells = data.get("cells") or block.get("children", [])
        if width <= 0 or len(cells) != prop["row_size"] * width:
            raise ValueError("表格单元格数量与行列信息不符，无法可靠还原")
        result = []
        for start in range(0, len(cells), width):
            row = [walk(cell) for cell in cells[start:start + width]]
            if markdown:
                row = [s.replace("|", r"\|").replace("\n", "<br>") for s in row]
                result.append("| " + " | ".join(row) + " |")
            else:
                result.append("\t".join(s.replace("\n", " / ") for s in row))
        if markdown and result:
            if not prop.get("header_row", True):
                result.insert(0, "|" + "  |" * width)
            result.insert(1, "|" + " --- |" * width)
        return "\n".join(result)

    def walk(key, number=0):
        if key in seen or key not in index:
            raise ValueError("文档块缺失或重复，无法确认正文完整")
        seen.add(key)
        b = index[key]
        kind = b["block_type"]
        if kind == 31:
            return table(b)
        body = next((v for v in b.values() if isinstance(v, dict) and "elements" in v), None)
        text = _inline(body["elements"], markdown, kind == 14) if body is not None else ""
        children = walk_many(b.get("children", []))
        prefix = ""
        if kind == 1:
            text = document.get("title") or text
            if markdown and text:
                prefix = "# "
            if text and children:
                return prefix + text + "\n\n" + children
        elif 3 <= kind <= 11 and markdown:
            prefix = "#" * min(kind - 1, 6) + " "
        elif kind == 12:
            prefix = "- "
        elif kind == 13:
            prefix = str(number or 1) + ". "
        elif kind == 14 and markdown:
            language = LANGUAGE.get(b.get("code", {}).get("style", {}).get("language"), "")
            fence = _fence(text, 3)
            text = fence + language + "\n" + text + ("" if text.endswith("\n") else "\n") + fence
        elif kind == 15 or "quote_container" in b:
            value = "\n".join(s for s in (text, children) if s)
            return "> " + value.replace("\n", "\n> ") if markdown else value
        elif "todo" in b:
            prefix = "- [x] " if b["todo"].get("style", {}).get("done") else "- [ ] "
        elif "divider" in b:
            text = "---"
        elif body is None:
            media = next((tag for tag in MEDIA if tag in b), None)
            if media:
                data = b[media] or {}
                caption = data.get("caption", {})
                detail = data.get("name") or (caption.get("content") if isinstance(caption, dict) else caption)
                text = "［" + MEDIA[media] + (" · " + str(detail) if detail else "") + "］"
            elif not children and kind != 32:
                text = f"［未展开的文档块 {kind}］"
        if children and prefix and kind in (12, 13, 17):
            children = "  " + children.replace("\n", "\n  ")
        return "\n".join(s for s in (prefix + text, children) if s)

    content = walk(root)
    if len(seen) != len(index):
        raise ValueError("有文档块未能按原文顺序定位，请用 --format json 核对完整块数据")
    return content
