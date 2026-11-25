"""分块：按标题层级切，段落不拆，表格单独成块。

规则：
  1. 每个切片只属于一个章节（最近的一、二级标题），章节路径写进切片，检索时一并参与匹配；
  2. 同一章节内的段落依次累积，超过 CHUNK_SIZE 字才另起一块；法规按“条”累积，不把一条拆到两块；
  3. 表格不与正文混在一起。行数不超过 TABLE_ROWS_PER_CHUNK 的表整表一块；更长的表按行分组，
     每组都带上表头，保证任何一块单独拿出来都看得懂；
  4. 单段超长（极少见）才按句号切。
"""
import re

from .config import CHUNK_SIZE, TABLE_ROWS_PER_CHUNK

SKIP_PARA = re.compile(r"^模拟数据：")


def table_to_text(rows):
    def line(r):
        return "| " + " | ".join(c.replace("|", "/") for c in r) + " |"
    out = [line(rows[0]), "| " + " | ".join("---" for _ in rows[0]) + " |"]
    out += [line(r) for r in rows[1:]]
    return "\n".join(out)


def _split_long(text, size):
    parts, cur = [], ""
    for sent in re.split(r"(?<=[。；！？])", text):
        if len(cur) + len(sent) > size and cur:
            parts.append(cur)
            cur = ""
        cur += sent
    if cur:
        parts.append(cur)
    return parts


def chunk_blocks(blocks, size=CHUNK_SIZE, table_rows=TABLE_ROWS_PER_CHUNK):
    chunks = []
    path = {}  # level -> heading
    buf, buf_page = [], None

    def section():
        return " › ".join(path[k] for k in sorted(path) if k >= 1)

    def flush():
        nonlocal buf, buf_page
        if buf:
            chunks.append(dict(section=section(), kind="text", page=buf_page, text="\n".join(buf)))
        buf, buf_page = [], None

    for b in blocks:
        t = b["type"]
        if t == "heading":
            lv = b.get("level", 1)
            if lv == 0:
                continue
            flush()
            path = {k: v for k, v in path.items() if k < lv}
            path[lv] = b["text"]
            continue
        if t == "table":
            flush()
            rows = b["rows"]
            header, body = rows[0], rows[1:]
            if len(body) <= table_rows:
                groups = [body]
            else:
                groups = [body[i:i + table_rows] for i in range(0, len(body), table_rows)]
            for gi, g in enumerate(groups):
                chunks.append(dict(section=section(), kind="table", page=b.get("page"),
                                   text=table_to_text([header] + g),
                                   note=f"表格第 {gi * table_rows + 1}–{gi * table_rows + len(g)} 行" if len(groups) > 1 else ""))
            continue
        text = b["text"].strip()
        if not text or b.get("meta") or SKIP_PARA.match(text) or text.startswith("文件编号"):
            continue
        pieces = _split_long(text, size) if len(text) > size else [text]
        for piece in pieces:
            if buf and sum(len(x) for x in buf) + len(piece) > size:
                flush()
            if not buf:
                buf_page = b.get("page")
            buf.append(piece)
    flush()
    for i, c in enumerate(chunks):
        c["seq"] = i
    return chunks


def index_text(title, chunk):
    """参与检索的文本：文档名 + 章节路径 + 正文。"""
    return f"{title} {chunk.get('section', '')}\n{chunk['text']}"
