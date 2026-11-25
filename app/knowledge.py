"""知识单元管理：导入（单篇、批量）、解析入库、增删改查、四维权限配置。

一篇文档就是一个知识单元，权限配置在文档上；文档下的切片可单独编辑、停用。
"""
import shutil
import threading
import uuid
from pathlib import Path

from . import db, retriever
from .chunker import chunk_blocks, index_text
from .config import UPLOAD_DIR
from .embedder import embed, to_blob
from .parser import parse_file

ALLOWED_EXT = {".pdf", ".docx", ".md", ".txt", ".markdown"}
ACL_KINDS = {"global", "department", "role", "user"}


def guess_category(rel_path):
    parts = Path(rel_path).parts
    for key in ("公开法规", "售后与客服", "商品知识", "平台规则", "内部制度"):
        if key in parts:
            return key
    return "未分类"


def set_acl(doc_id, acl, user_id=None):
    rows = []
    for a in acl or []:
        kind = a.get("kind")
        if kind not in ACL_KINDS:
            raise ValueError(f"未知的权限类型：{kind}")
        ref = None if kind == "global" else int(a["ref_id"])
        rows.append((doc_id, kind, ref))
    with db.tx() as c:
        c.execute("DELETE FROM doc_acl WHERE doc_id=?", (doc_id,))
        c.executemany("INSERT INTO doc_acl (doc_id, kind, ref_id) VALUES (?,?,?)", rows)
    if user_id is not None:
        db.audit(user_id, "设置权限", doc_id, acl)
    retriever.invalidate()


def get_acl(doc_id):
    return [dict(kind=r["kind"], ref_id=r["ref_id"]) for r in db.q("SELECT kind, ref_id FROM doc_acl WHERE doc_id=?", (doc_id,))]


def create_document(src_path, filename, category=None, acl=None, user_id=None, keep_copy=True):
    """登记文档并解析入库，返回文档 id。解析失败时文档状态记为 failed，错误写进 error。"""
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_EXT:
        raise ValueError(f"不支持的文件格式：{ext}")
    t = db.now()
    doc_id = db.x("""INSERT INTO documents (title, filename, fmt, category, import_status, created_by, created_at, updated_at)
                     VALUES (?,?,?,?,?,?,?,?)""",
                  (Path(filename).stem, Path(filename).name, ext.lstrip("."), category or guess_category(filename), "parsing", user_id, t, t))
    stored = src_path
    if keep_copy:
        stored = UPLOAD_DIR / f"{doc_id}{ext}"
        shutil.copyfile(src_path, stored)
    db.x("UPDATE documents SET file_path=? WHERE id=?", (str(stored), doc_id))
    set_acl(doc_id, acl if acl is not None else [dict(kind="global")])
    ingest(doc_id)
    return doc_id


def ingest(doc_id):
    d = db.q1("SELECT * FROM documents WHERE id=?", (doc_id,))
    try:
        meta, blocks = parse_file(d["file_path"], d["filename"])
        chunks = chunk_blocks(blocks)
        if not chunks:
            raise ValueError("文档解析后没有可入库的内容")
        db.x("UPDATE documents SET import_status='embedding' WHERE id=?", (doc_id,))
        vecs = embed([index_text(meta["title"], c) for c in chunks])
        with db.tx() as c:
            c.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
            c.executemany(
                "INSERT INTO chunks (doc_id, seq, section, kind, page, text, vec) VALUES (?,?,?,?,?,?,?)",
                [(doc_id, ch["seq"], ch["section"], ch["kind"], ch.get("page"),
                  ch["text"] if not ch.get("note") else f"{ch['text']}\n（{ch['note']}）", to_blob(v))
                 for ch, v in zip(chunks, vecs)])
            c.execute("""UPDATE documents SET title=?, doc_no=?, version=?, effective_date=?, owner_dept=?, status=?,
                         chunk_count=?, import_status='done', error=NULL, updated_at=? WHERE id=?""",
                      (meta["title"], meta.get("doc_no"), meta.get("version"), meta.get("effective_date"), meta.get("owner_dept"),
                       meta.get("status", "有效"), len(chunks), db.now(), doc_id))
    except Exception as e:  # noqa: BLE001 —— 解析失败要落到文档状态上，不能让批量任务整体中断
        db.x("UPDATE documents SET import_status='failed', error=? WHERE id=?", (str(e)[:500], doc_id))
        raise
    finally:
        retriever.invalidate()


# ---------------------------------------------------------------- 批量导入（后台线程 + 进度查询）

def start_batch(files, category=None, acl=None, user_id=None):
    """files: [(临时路径, 原文件名)]。立即返回任务 id，前端轮询进度。"""
    job_id = uuid.uuid4().hex[:12]
    items = [dict(filename=f, status="waiting") for _, f in files]
    db.x("INSERT INTO import_jobs (id, total, status, items, created_by, created_at) VALUES (?,?,?,?,?,?)",
         (job_id, len(files), "running", db.dumps(items), user_id, db.now()))

    def run():
        done = failed = 0
        for i, (path, fname) in enumerate(files):
            items[i]["status"] = "parsing"
            db.x("UPDATE import_jobs SET items=? WHERE id=?", (db.dumps(items), job_id))
            try:
                doc_id = create_document(path, fname, category=category, acl=acl, user_id=user_id)
                d = db.q1("SELECT chunk_count FROM documents WHERE id=?", (doc_id,))
                items[i].update(status="done", doc_id=doc_id, chunks=d["chunk_count"])
                done += 1
            except Exception as e:  # noqa: BLE001
                items[i].update(status="failed", error=str(e)[:200])
                failed += 1
            finally:
                Path(path).unlink(missing_ok=True)
            db.x("UPDATE import_jobs SET done=?, failed=?, items=? WHERE id=?", (done, failed, db.dumps(items), job_id))
        db.x("UPDATE import_jobs SET status='finished' WHERE id=?", (job_id,))
        db.audit(user_id, "批量导入", job_id, f"成功 {done}，失败 {failed}")

    threading.Thread(target=run, daemon=True).start()
    return job_id


def job_status(job_id):
    j = db.q1("SELECT * FROM import_jobs WHERE id=?", (job_id,))
    if j:
        j["items"] = db.loads(j["items"], [])
    return j


# ---------------------------------------------------------------- 切片编辑

def update_chunk(chunk_id, text=None, enabled=None, user_id=None):
    c = db.q1("SELECT c.*, d.title FROM chunks c JOIN documents d ON d.id=c.doc_id WHERE c.id=?", (chunk_id,))
    if not c:
        raise KeyError(chunk_id)
    if text is not None and text.strip() != c["text"]:
        vec = embed([index_text(c["title"], dict(c, text=text))])[0]
        db.x("UPDATE chunks SET text=?, vec=? WHERE id=?", (text.strip(), to_blob(vec), chunk_id))
    if enabled is not None:
        db.x("UPDATE chunks SET enabled=? WHERE id=?", (1 if enabled else 0, chunk_id))
    db.audit(user_id, "编辑切片", chunk_id, dict(text_changed=text is not None, enabled=enabled))
    retriever.invalidate()


def add_chunk(doc_id, text, section="", user_id=None):
    d = db.q1("SELECT title FROM documents WHERE id=?", (doc_id,))
    seq = (db.q1("SELECT MAX(seq) m FROM chunks WHERE doc_id=?", (doc_id,))["m"] or 0) + 1
    vec = embed([index_text(d["title"], dict(section=section, text=text))])[0]
    cid = db.x("INSERT INTO chunks (doc_id, seq, section, kind, text, vec) VALUES (?,?,?,?,?,?)",
               (doc_id, seq, section, "text", text.strip(), to_blob(vec)))
    db.x("UPDATE documents SET chunk_count=(SELECT COUNT(*) FROM chunks WHERE doc_id=?), updated_at=? WHERE id=?", (doc_id, db.now(), doc_id))
    db.audit(user_id, "新增切片", doc_id, cid)
    retriever.invalidate()
    return cid


def delete_chunk(chunk_id, user_id=None):
    c = db.q1("SELECT doc_id FROM chunks WHERE id=?", (chunk_id,))
    db.x("DELETE FROM chunks WHERE id=?", (chunk_id,))
    if c:
        db.x("UPDATE documents SET chunk_count=(SELECT COUNT(*) FROM chunks WHERE doc_id=?) WHERE id=?", (c["doc_id"], c["doc_id"]))
    db.audit(user_id, "删除切片", chunk_id)
    retriever.invalidate()


def delete_document(doc_id, user_id=None):
    d = db.q1("SELECT * FROM documents WHERE id=?", (doc_id,))
    if not d:
        return
    with db.tx() as c:
        c.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
        c.execute("DELETE FROM doc_acl WHERE doc_id=?", (doc_id,))
        c.execute("DELETE FROM documents WHERE id=?", (doc_id,))
    if d["file_path"] and Path(d["file_path"]).parent == UPLOAD_DIR:
        Path(d["file_path"]).unlink(missing_ok=True)
    db.audit(user_id, "删除文档", doc_id, d["title"])
    retriever.invalidate()


def update_document(doc_id, fields, user_id=None):
    allowed = {"title", "category", "status", "enabled", "version", "effective_date", "owner_dept", "doc_no"}
    sets = {k: v for k, v in fields.items() if k in allowed}
    if not sets:
        return
    db.x(f"UPDATE documents SET {', '.join(f'{k}=?' for k in sets)}, updated_at=? WHERE id=?", (*sets.values(), db.now(), doc_id))
    db.audit(user_id, "编辑文档", doc_id, sets)
    retriever.invalidate()


def reparse(doc_id, user_id=None):
    ingest(doc_id)
    db.audit(user_id, "重新解析", doc_id)
