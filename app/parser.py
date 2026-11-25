"""文档解析：PDF、Word、Markdown、TXT 统一解析成块序列。

块的类型：
  heading  标题，带层级 level
  para     段落
  table    表格，rows 为二维列表，第一行视为表头

PDF 的处理要点：
  - 表格用 pdfplumber 定位，表格区域内的文字不再当段落重复提取；
  - 同一表格跨页时（下一页顶部第一个元素是列数相同的表格），合并成一张表，重复的表头行去掉；
  - 行尾接近版心右边界的行视为自动换行，与下一行拼接，恢复成完整段落。
"""
import re
from pathlib import Path

CN_NUM = "一二三四五六七八九十百零〇"
RE_CHAPTER = re.compile(rf"^第[{CN_NUM}\d]+[章编]\s*\S*")
RE_SECTION = re.compile(rf"^第[{CN_NUM}\d]+节\s*\S*")
RE_CN_HEAD = re.compile(rf"^[{CN_NUM}]+、\s*\S+")
RE_CN_SUB = re.compile(rf"^（[{CN_NUM}]+）\s*\S+")
RE_ARTICLE = re.compile(rf"^第[{CN_NUM}\d]+条")
RE_META = re.compile(r"文件编号[:：]\s*(\S+)|版本[:：]\s*(\S+)|生效日期[:：]\s*(\S+)|归口部门[:：]\s*(\S+)")


def clean_cell(v):
    if v is None:
        return ""
    v = str(v).strip()
    # 单元格内换行：中文之间直接拼接，其余保留一个空格
    v = re.sub(r"(?<=[一-鿿，、（）；：])\n(?=[一-鿿，、（）；：\d])", "", v)
    v = re.sub(r"\s*\n\s*", " ", v)
    return v


def _heading_level(text):
    """纯文本（PDF、TXT）里按编号判断标题层级；不是标题返回 0。"""
    t = text.strip()
    if len(t) > 40:
        return 0
    if RE_CHAPTER.match(t):
        return 1
    if RE_SECTION.match(t):
        return 2
    if RE_CN_HEAD.match(t) and not t.endswith(("。", "；")):
        return 1
    if RE_CN_SUB.match(t) and not t.endswith(("。", "；")) and len(t) <= 24:
        return 2
    return 0


# ---------------------------------------------------------------- Markdown / TXT

def parse_markdown(text):
    blocks, para, table = [], [], []

    def flush_para():
        if para:
            blocks.append(dict(type="para", text="".join(para).strip()))
            para.clear()

    def flush_table():
        if table:
            rows = [r for r in table if not re.fullmatch(r"\|?\s*:?-{2,}.*", r.strip())]
            rows = [[clean_cell(c) for c in r.strip().strip("|").split("|")] for r in rows]
            if rows:
                blocks.append(dict(type="table", rows=rows))
            table.clear()

    for raw in text.splitlines():
        line = raw.rstrip()
        s = line.strip()
        if s.startswith("|"):
            flush_para()
            table.append(s)
            continue
        flush_table()
        if not s:
            flush_para()
            continue
        m = re.match(r"^(#{1,6})\s+(.*)", s)
        if m:
            flush_para()
            blocks.append(dict(type="heading", level=len(m.group(1)), text=m.group(2).strip()))
            continue
        if s.startswith(">"):
            flush_para()
            blocks.append(dict(type="para", text=s.lstrip("> ").strip(), meta=True))
            continue
        if re.match(r"^([-*+]|\d+[.、)]|（\d+）)\s*", s):
            flush_para()
            blocks.append(dict(type="para", text=re.sub(r"^[-*+]\s+", "", s)))
            continue
        para.append(s)
    flush_para()
    flush_table()
    # 以“# 标题”开头时，第一个一级标题是文档标题，不进章节路径
    if blocks and blocks[0]["type"] == "heading" and blocks[0]["level"] == 1:
        blocks[0]["level"] = 0
    return blocks


def parse_txt(text):
    if re.search(r"^#{1,3}\s", text, re.M):
        return parse_markdown(text)
    blocks = []
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    first = True
    for p in paras:
        lines = [l.strip() for l in p.splitlines() if l.strip()]
        for line in lines:
            if first:
                blocks.append(dict(type="heading", level=0, text=line))
                first = False
                continue
            lv = _heading_level(line)
            if lv:
                blocks.append(dict(type="heading", level=lv, text=line))
            else:
                blocks.append(dict(type="para", text=line))
    return blocks


# ---------------------------------------------------------------- Word

def parse_docx(path):
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    d = docx.Document(str(path))
    blocks = []
    for el in d.element.body.iterchildren():
        tag = el.tag.split("}")[-1]
        if tag == "p":
            p = Paragraph(el, d)
            text = p.text.strip()
            if not text:
                continue
            style = (p.style.name if p.style is not None else "") or ""
            if style == "Title":
                blocks.append(dict(type="heading", level=0, text=text))
            elif style.startswith("Heading"):
                try:
                    lv = int(style.split()[-1])
                except ValueError:
                    lv = 1
                blocks.append(dict(type="heading", level=lv, text=text))
            else:
                lv = _heading_level(text) if style == "Normal" and not RE_ARTICLE.match(text) else 0
                if lv and len(text) <= 20:
                    blocks.append(dict(type="heading", level=lv, text=text))
                else:
                    blocks.append(dict(type="para", text=text))
        elif tag == "tbl":
            t = Table(el, d)
            rows = []
            for r in t.rows:
                cells = []
                prev = None
                for c in r.cells:
                    # 合并单元格在 python-docx 中会重复返回同一个 cell，去重
                    if prev is not None and c._tc is prev:
                        continue
                    prev = c._tc
                    cells.append(clean_cell(c.text))
                rows.append(cells)
            if rows:
                blocks.append(dict(type="table", rows=rows))
    return blocks


# ---------------------------------------------------------------- PDF

def parse_pdf(path):
    import pdfplumber

    pages_items = []  # 每页：[(top, kind, payload)]
    with pdfplumber.open(str(path)) as pdf:
        for pno, page in enumerate(pdf.pages, start=1):
            items = []
            tables = page.find_tables()
            bboxes = [t.bbox for t in tables]
            for t in tables:
                rows = [[clean_cell(c) for c in r] for r in t.extract()]
                rows = [r for r in rows if any(r)]
                if rows:
                    items.append((t.bbox[1], "table", dict(rows=rows, bbox=t.bbox)))

            def outside(obj):
                cx = (obj["x0"] + obj["x1"]) / 2
                cy = (obj["top"] + obj["bottom"]) / 2
                return not any(b[0] - 1 <= cx <= b[2] + 1 and b[1] - 1 <= cy <= b[3] + 1 for b in bboxes)

            text_page = page.filter(lambda o: o.get("object_type") != "char" or outside(o))
            lines = text_page.extract_text_lines(layout=False, strip=True)
            right = max([l["x1"] for l in lines], default=page.width)
            for l in lines:
                items.append((l["top"], "line", dict(text=l["text"], x0=l["x0"], x1=l["x1"], right=right)))
            items.sort(key=lambda it: it[0])
            pages_items.append((pno, page.height, items))

    blocks = []
    buf, buf_page = [], None

    def flush():
        nonlocal buf
        if buf:
            text = "".join(buf).strip()
            lv = _heading_level(text)
            if not blocks:
                blocks.append(dict(type="heading", level=0, text=text, page=buf_page))
            elif lv:
                blocks.append(dict(type="heading", level=lv, text=text, page=buf_page))
            else:
                blocks.append(dict(type="para", text=text, page=buf_page))
            buf = []

    for pno, height, items in pages_items:
        for idx, (top, kind, data) in enumerate(items):
            if kind == "table":
                flush()
                rows = data["rows"]
                prev = blocks[-1] if blocks else None
                # 跨页续表：本页第一个元素是表格，上一个块也是表格且在上一页，列数相同
                if (idx == 0 and prev and prev["type"] == "table" and prev.get("page_end") == pno - 1
                        and len(prev["rows"][0]) == len(rows[0])):
                    if rows[0] == prev["rows"][0]:
                        rows = rows[1:]
                    prev["rows"].extend(rows)
                    prev["page_end"] = pno
                else:
                    blocks.append(dict(type="table", rows=rows, page=pno, page_end=pno))
                continue
            text = data["text"]
            starts_new = (_heading_level(text) or RE_ARTICLE.match(text) or re.match(r"^(\d+[.、]|（\d+）|[-•])\s*", text))
            if starts_new:
                flush()
            if not buf:
                buf_page = pno
            buf.append(text)
            # 行尾没到右边界（离版心右沿超过一个半字宽），说明是段落结尾
            if data["x1"] < data["right"] - 16 or _heading_level(text) or not blocks:
                flush()
        # 换页不打断段落：上一页最后一行写满时自然与下一页首行拼接
    flush()
    return blocks


# ---------------------------------------------------------------- 入口

def extract_meta(blocks, filename):
    # 标题用文件名（去掉扩展名），与用户在文件夹里看到的一致；文内大标题只用于分块
    title = Path(filename).stem
    meta = dict(title=title)
    head_text = " ".join(b.get("text", "") for b in blocks[:6] if b["type"] in ("para", "heading"))
    for m in RE_META.finditer(head_text):
        if m.group(1):
            meta["doc_no"] = m.group(1)
        if m.group(2):
            meta["version"] = m.group(2)
        if m.group(3):
            meta["effective_date"] = m.group(3)
        if m.group(4):
            meta["owner_dept"] = m.group(4)
    m = re.search(r"(\d{4})年(\d{1,2})月(\d{1,2})日\s*施行", head_text)
    if m and "effective_date" not in meta:
        meta["effective_date"] = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    full = filename + " " + head_text
    meta["status"] = "已废止" if re.search(r"已废止|已失效", full) else "有效"
    return meta


def parse_file(path, filename=None):
    path = Path(path)
    filename = filename or path.name
    ext = Path(filename).suffix.lower()
    if ext == ".pdf":
        blocks = parse_pdf(path)
    elif ext == ".docx":
        blocks = parse_docx(path)
    elif ext in (".md", ".markdown"):
        blocks = parse_markdown(path.read_text(encoding="utf-8", errors="ignore"))
    elif ext == ".txt":
        raw = path.read_bytes()
        for enc in ("utf-8", "gb18030"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        blocks = parse_txt(text)
    else:
        raise ValueError(f"不支持的文件格式：{ext}（支持 PDF、DOCX、MD、TXT）")
    blocks = [b for b in blocks if b.get("text") or b.get("rows")]
    if not blocks:
        raise ValueError("没有解析出任何文字。扫描件需要先做 OCR。")
    meta = extract_meta(blocks, filename)
    return meta, blocks
