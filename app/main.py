"""HTTP 接口。启动：uvicorn app.main:app --port 8002 ，浏览器打开 http://127.0.0.1:8002"""
import json
import tempfile
from pathlib import Path
from typing import List, Optional

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config, dashboard, db, faq, gaps, knowledge, llm, qa, retriever
from .auth import PERMISSIONS, acl_cache, acl_labels, can_read, check_password, hash_password, make_token, parse_token, user_context

app = FastAPI(title="青禾优选 客服知识库平台", version="1.0")
WEB = Path(__file__).resolve().parents[1] / "web"


# ---------------------------------------------------------------- 鉴权

def current(authorization: Optional[str] = Header(None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "未登录或登录已过期")
    uid = parse_token(authorization[7:])
    ctx = user_context(uid) if uid else None
    if not ctx:
        raise HTTPException(401, "未登录或登录已过期")
    return ctx


def need(*perms):
    def dep(ctx=Depends(current)):
        if not any(p in ctx["perms"] for p in perms):
            raise HTTPException(403, f"没有操作权限（需要：{'或'.join(PERMISSIONS.get(p, p) for p in perms)}）")
        return ctx
    return dep


def public_user(ctx):
    return dict(id=ctx["id"], username=ctx["username"], name=ctx["name"], title=ctx["title"], dept_id=ctx["dept_id"],
                dept_name=ctx["dept_name"], roles=ctx["roles"], perms=sorted(ctx["perms"]))


class LoginIn(BaseModel):
    username: str
    password: str


@app.post("/api/login")
def login(body: LoginIn):
    u = db.q1("SELECT id, password_hash, status FROM users WHERE username=?", (body.username.strip(),))
    if not u or not check_password(body.password, u["password_hash"]):
        raise HTTPException(400, "用户名或密码错误")
    if u["status"] != "active":
        raise HTTPException(403, "账号已停用")
    db.audit(u["id"], "登录")
    return dict(token=make_token(u["id"]), user=public_user(user_context(u["id"])))


@app.get("/api/me")
def me(ctx=Depends(current)):
    return public_user(ctx)


@app.get("/api/system")
def system(ctx=Depends(current)):
    return dict(llm_online=llm.online(), llm_model=config.LLM_MODEL if llm.online() else "离线模式（未配置密钥）",
                llm_base_url=config.LLM_BASE_URL, embed_provider=config.EMBED_PROVIDER, embed_model=config.EMBED_MODEL,
                rerank=config.RERANK_PROVIDER, relevance_threshold=config.RELEVANCE_THRESHOLD, faq_hit_threshold=config.FAQ_HIT_THRESHOLD)


@app.get("/api/permissions")
def permissions(ctx=Depends(current)):
    return [dict(code=k, name=v) for k, v in PERMISSIONS.items()]


# ---------------------------------------------------------------- 问答

class ChatIn(BaseModel):
    question: str
    session_id: Optional[str] = None


@app.post("/api/chat/stream")
def chat_stream(body: ChatIn, ctx=Depends(need("chat:use"))):
    if not body.question.strip():
        raise HTTPException(400, "问题不能为空")
    if body.session_id:
        s = db.q1("SELECT user_id FROM sessions WHERE id=?", (body.session_id,))
        if not s or s["user_id"] != ctx["id"]:
            raise HTTPException(404, "会话不存在")

    def gen():
        try:
            for ev in qa.answer_stream(ctx, body.question, body.session_id):
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        except Exception as e:  # noqa: BLE001
            yield f"data: {json.dumps(dict(event='error', text=str(e)), ensure_ascii=False)}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/sessions")
def sessions(ctx=Depends(need("chat:use"))):
    return db.q("SELECT id, title, created_at, updated_at FROM sessions WHERE user_id=? ORDER BY updated_at DESC LIMIT 50", (ctx["id"],))


@app.get("/api/sessions/{sid}/messages")
def session_messages(sid: str, ctx=Depends(need("chat:use"))):
    s = db.q1("SELECT user_id FROM sessions WHERE id=?", (sid,))
    if not s or s["user_id"] != ctx["id"]:
        raise HTTPException(404, "会话不存在")
    rows = db.q("SELECT role, content, meta, created_at FROM messages WHERE session_id=? ORDER BY id", (sid,))
    for r in rows:
        r["meta"] = db.loads(r["meta"], {})
    return rows


@app.delete("/api/sessions/{sid}")
def delete_session(sid: str, ctx=Depends(need("chat:use"))):
    db.x("DELETE FROM messages WHERE session_id IN (SELECT id FROM sessions WHERE id=? AND user_id=?)", (sid, ctx["id"]))
    db.x("DELETE FROM sessions WHERE id=? AND user_id=?", (sid, ctx["id"]))
    return dict(ok=True)


class FeedbackIn(BaseModel):
    log_id: int
    value: int  # 1 有用，-1 没用


@app.post("/api/feedback")
def feedback(body: FeedbackIn, ctx=Depends(need("chat:use"))):
    db.x("UPDATE qa_logs SET feedback=? WHERE id=? AND user_id=?", (1 if body.value > 0 else -1, body.log_id, ctx["id"]))
    return dict(ok=True)


# ---------------------------------------------------------------- 知识管理

def _doc_row(d):
    d = dict(d)
    d.pop("file_path", None)
    d["acl_labels"] = acl_labels(d["id"])
    return d


@app.get("/api/docs")
def list_docs(keyword: str = "", category: str = "", status: str = "", ctx=Depends(need("kb:view"))):
    rows = db.q("SELECT * FROM documents ORDER BY category, id")
    manage = bool({"kb:edit", "kb:acl", "kb:delete"} & ctx["perms"])
    acl = acl_cache()
    out = []
    for d in rows:
        readable = can_read(acl.get(d["id"], []), ctx)
        if not manage and not readable:
            continue  # 普通员工只看得到自己有权读取的知识
        if keyword and keyword not in d["title"] and keyword not in (d["doc_no"] or ""):
            continue
        if category and d["category"] != category:
            continue
        if status and d["status"] != status and d["import_status"] != status:
            continue
        r = _doc_row(d)
        r["readable"] = readable
        out.append(r)
    cats = sorted({d["category"] for d in rows})
    return dict(items=out, categories=cats, manage=manage)


@app.get("/api/docs/{doc_id}")
def doc_detail(doc_id: int, ctx=Depends(need("kb:view"))):
    d = db.q1("SELECT * FROM documents WHERE id=?", (doc_id,))
    if not d:
        raise HTTPException(404, "文档不存在")
    manage = bool({"kb:edit", "kb:acl"} & ctx["perms"])
    if not manage and not can_read(acl_cache().get(doc_id, []), ctx):
        raise HTTPException(403, "无权查看该知识")
    chunks = db.q("SELECT id, seq, section, kind, page, text, enabled FROM chunks WHERE doc_id=? ORDER BY seq", (doc_id,))
    return dict(doc=_doc_row(d), chunks=chunks, acl=knowledge.get_acl(doc_id))


@app.get("/api/docs/{doc_id}/file")
def doc_file(doc_id: int, ctx=Depends(need("kb:view"))):
    d = db.q1("SELECT * FROM documents WHERE id=?", (doc_id,))
    if not d or not d["file_path"] or not Path(d["file_path"]).exists():
        raise HTTPException(404, "原文件不存在")
    if not can_read(acl_cache().get(doc_id, []), ctx) and "kb:edit" not in ctx["perms"]:
        raise HTTPException(403, "无权下载")
    return FileResponse(d["file_path"], filename=d["filename"])


def _save_upload(f: UploadFile):
    suffix = Path(f.filename).suffix.lower()
    if suffix not in knowledge.ALLOWED_EXT:
        raise HTTPException(400, f"不支持的文件格式：{f.filename}")
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix, dir=config.UPLOAD_DIR)
    tmp.write(f.file.read())
    tmp.close()
    return tmp.name


def _parse_acl(acl_json):
    try:
        acl = json.loads(acl_json) if acl_json else [dict(kind="global")]
        assert isinstance(acl, list)
        return acl
    except Exception:
        raise HTTPException(400, "权限参数格式错误")


@app.post("/api/docs/upload")
def upload_doc(file: UploadFile = File(...), category: str = Form(""), acl: str = Form(""), ctx=Depends(need("kb:import"))):
    path = _save_upload(file)
    try:
        doc_id = knowledge.create_document(path, file.filename, category=category or None, acl=_parse_acl(acl), user_id=ctx["id"])
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"解析失败：{e}")
    finally:
        Path(path).unlink(missing_ok=True)
    db.audit(ctx["id"], "导入文档", doc_id, file.filename)
    return _doc_row(db.q1("SELECT * FROM documents WHERE id=?", (doc_id,)))


@app.post("/api/docs/batch")
def batch_upload(files: List[UploadFile] = File(...), category: str = Form(""), acl: str = Form(""), ctx=Depends(need("kb:import"))):
    saved = [(_save_upload(f), f.filename) for f in files]
    job = knowledge.start_batch(saved, category=category or None, acl=_parse_acl(acl), user_id=ctx["id"])
    return dict(job_id=job, total=len(saved))


@app.get("/api/jobs/{job_id}")
def job(job_id: str, ctx=Depends(need("kb:import"))):
    j = knowledge.job_status(job_id)
    if not j:
        raise HTTPException(404, "任务不存在")
    return j


class DocIn(BaseModel):
    title: Optional[str] = None
    category: Optional[str] = None
    status: Optional[str] = None
    enabled: Optional[int] = None
    version: Optional[str] = None
    effective_date: Optional[str] = None
    owner_dept: Optional[str] = None
    doc_no: Optional[str] = None


@app.put("/api/docs/{doc_id}")
def edit_doc(doc_id: int, body: DocIn, ctx=Depends(need("kb:edit"))):
    knowledge.update_document(doc_id, body.model_dump(exclude_none=True), ctx["id"])
    return _doc_row(db.q1("SELECT * FROM documents WHERE id=?", (doc_id,)))


@app.delete("/api/docs/{doc_id}")
def del_doc(doc_id: int, ctx=Depends(need("kb:delete"))):
    knowledge.delete_document(doc_id, ctx["id"])
    return dict(ok=True)


@app.post("/api/docs/{doc_id}/reparse")
def reparse(doc_id: int, ctx=Depends(need("kb:edit"))):
    try:
        knowledge.reparse(doc_id, ctx["id"])
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"解析失败：{e}")
    return _doc_row(db.q1("SELECT * FROM documents WHERE id=?", (doc_id,)))


class AclIn(BaseModel):
    acl: list


@app.put("/api/docs/{doc_id}/acl")
def set_acl(doc_id: int, body: AclIn, ctx=Depends(need("kb:acl"))):
    try:
        knowledge.set_acl(doc_id, body.acl, ctx["id"])
    except (ValueError, KeyError) as e:
        raise HTTPException(400, str(e))
    return dict(acl=knowledge.get_acl(doc_id), labels=acl_labels(doc_id))


class BatchAclIn(BaseModel):
    doc_ids: List[int]
    acl: list


@app.post("/api/docs/acl/batch")
def set_acl_batch(body: BatchAclIn, ctx=Depends(need("kb:acl"))):
    for d in body.doc_ids:
        knowledge.set_acl(d, body.acl, ctx["id"])
    return dict(ok=True, count=len(body.doc_ids))


@app.get("/api/acl/simulate")
def acl_simulate(user_id: int, ctx=Depends(need("kb:acl"))):
    """权限模拟：某个用户能读哪些知识、靠哪条规则读到。"""
    target = user_context(user_id)
    if not target:
        raise HTTPException(404, "用户不存在")
    acl = acl_cache()
    out = []
    for d in db.q("SELECT id, title, category FROM documents ORDER BY category, id"):
        rules = acl.get(d["id"], [])
        why = []
        for a in rules:
            if a["kind"] == "global":
                why.append("全局公开")
            elif a["kind"] == "department" and a["ref_id"] in target["dept_chain"]:
                why.append("部门")
            elif a["kind"] == "role" and a["ref_id"] in target["role_ids"]:
                why.append("角色")
            elif a["kind"] == "user" and a["ref_id"] == target["id"]:
                why.append("个人")
        out.append(dict(doc_id=d["id"], title=d["title"], category=d["category"], readable=bool(why), via=why, acl_labels=acl_labels(d["id"])))
    return dict(user=public_user(target), items=out, readable=sum(1 for o in out if o["readable"]), total=len(out))


class ChunkIn(BaseModel):
    text: Optional[str] = None
    enabled: Optional[bool] = None
    section: Optional[str] = ""


@app.put("/api/chunks/{chunk_id}")
def edit_chunk(chunk_id: int, body: ChunkIn, ctx=Depends(need("kb:edit"))):
    try:
        knowledge.update_chunk(chunk_id, body.text, body.enabled, ctx["id"])
    except KeyError:
        raise HTTPException(404, "切片不存在")
    return db.q1("SELECT id, seq, section, kind, page, text, enabled FROM chunks WHERE id=?", (chunk_id,))


@app.post("/api/docs/{doc_id}/chunks")
def new_chunk(doc_id: int, body: ChunkIn, ctx=Depends(need("kb:edit"))):
    if not body.text or not body.text.strip():
        raise HTTPException(400, "内容不能为空")
    cid = knowledge.add_chunk(doc_id, body.text, body.section or "", ctx["id"])
    return db.q1("SELECT id, seq, section, kind, page, text, enabled FROM chunks WHERE id=?", (cid,))


@app.delete("/api/chunks/{chunk_id}")
def del_chunk(chunk_id: int, ctx=Depends(need("kb:edit"))):
    knowledge.delete_chunk(chunk_id, ctx["id"])
    return dict(ok=True)


class SearchIn(BaseModel):
    query: str
    mode: str = "hybrid"
    as_user: Optional[int] = None


@app.post("/api/search/test")
def search_test(body: SearchIn, ctx=Depends(need("kb:edit", "kb:acl"))):
    """命中测试：看某个问题召回了哪些切片、各路分数，以及按某个用户身份过滤后的结果。"""
    target = user_context(body.as_user) if body.as_user else None
    r = retriever.search(body.query, target, mode=body.mode, top_k=10)
    keep = ("id", "doc_id", "title", "section", "kind", "text", "status", "vec_score", "bm25", "rrf")
    return dict(hits=[{k: c.get(k) for k in keep} for c in r["hits"]],
                denied=[{k: c.get(k) for k in ("id", "doc_id", "title", "section", "vec_score")} for c in r["denied"]],
                top_score=r["top_score"], threshold=config.RELEVANCE_THRESHOLD)


# ---------------------------------------------------------------- FAQ 与知识缺口

class MineIn(BaseModel):
    days: int = 30
    min_count: Optional[int] = None


@app.post("/api/faq/mine")
def faq_mine(body: MineIn, ctx=Depends(need("faq:review"))):
    return faq.mine(body.days, body.min_count, user_id=ctx["id"])


@app.get("/api/faq/candidates")
def faq_candidates(status: str = "pending", ctx=Depends(need("faq:review"))):
    rows = db.q("SELECT id, question, variants, count, answer, citations, confidence, status, created_at, reviewed_at FROM faq_candidates "
                "WHERE (?='' OR status=?) ORDER BY count DESC, id DESC", (status, status))
    for r in rows:
        r["variants"] = db.loads(r["variants"], [])
        r["citations"] = db.loads(r["citations"], [])
    return rows


class PublishIn(BaseModel):
    question: Optional[str] = None
    answer: Optional[str] = None


@app.post("/api/faq/candidates/{cid}/publish")
def faq_publish(cid: int, body: PublishIn, ctx=Depends(need("faq:review"))):
    return dict(faq_id=faq.publish(cid, body.question, body.answer, ctx["id"]))


@app.post("/api/faq/candidates/{cid}/reject")
def faq_reject(cid: int, ctx=Depends(need("faq:review"))):
    faq.reject(cid, ctx["id"])
    return dict(ok=True)


@app.get("/api/faqs")
def faq_list(ctx=Depends(need("faq:review"))):
    rows = db.q("SELECT id, question, answer, doc_ids, citations, enabled, hits, created_at FROM faqs ORDER BY hits DESC, id DESC")
    for r in rows:
        r["citations"] = db.loads(r["citations"], [])
    return rows


class FaqIn(BaseModel):
    question: Optional[str] = None
    answer: Optional[str] = None
    enabled: Optional[int] = None


@app.post("/api/faqs")
def faq_create(body: FaqIn, ctx=Depends(need("faq:review"))):
    if not body.question or not body.answer:
        raise HTTPException(400, "问题和答案都不能为空")
    return dict(id=faq.create_manual(body.question, body.answer, ctx["id"]))


@app.put("/api/faqs/{fid}")
def faq_update(fid: int, body: FaqIn, ctx=Depends(need("faq:review"))):
    faq.update_faq(fid, body.model_dump(exclude_none=True), ctx["id"])
    return dict(ok=True)


@app.delete("/api/faqs/{fid}")
def faq_delete(fid: int, ctx=Depends(need("faq:review"))):
    faq.delete_faq(fid, ctx["id"])
    return dict(ok=True)


@app.get("/api/gaps")
def gap_list(status: str = "", ctx=Depends(need("gap:manage"))):
    depts = {d["id"]: d["name"] for d in db.q("SELECT id, name FROM departments")}
    rows = db.q("SELECT id, question, variants, count, dept_ids, max_score, suggested_category, status, task_note, assignee_dept, first_asked, last_asked "
                "FROM gaps WHERE (?='' OR status=?) ORDER BY count DESC, last_asked DESC", (status, status))
    for r in rows:
        r["variants"] = db.loads(r["variants"], [])
        r["depts"] = [depts.get(i, "") for i in db.loads(r["dept_ids"], []) or []]
        r["assignee_name"] = depts.get(r["assignee_dept"], "")
        r["status_name"] = gaps.STATUS.get(r["status"], r["status"])
    return rows


class GapIn(BaseModel):
    status: Optional[str] = None
    task_note: Optional[str] = None
    assignee_dept: Optional[int] = None


@app.put("/api/gaps/{gid}")
def gap_update(gid: int, body: GapIn, ctx=Depends(need("gap:manage"))):
    try:
        gaps.update(gid, body.status, body.task_note, body.assignee_dept, ctx["id"])
    except ValueError as e:
        raise HTTPException(400, str(e))
    return dict(ok=True)


# ---------------------------------------------------------------- 看板与日志

@app.get("/api/dashboard")
def dash(days: int = 7, ctx=Depends(need("dash:view"))):
    return dashboard.stats(days)


@app.get("/api/logs")
def logs(outcome: str = "", keyword: str = "", user_id: Optional[int] = None, days: int = 0, page: int = 1, size: int = 20,
         ctx=Depends(need("log:view"))):
    where, params = ["1=1"], []
    if outcome:
        where.append("l.outcome=?")
        params.append(outcome)
    if keyword:
        where.append("l.question LIKE ?")
        params.append(f"%{keyword}%")
    if user_id:
        where.append("l.user_id=?")
        params.append(user_id)
    if days:
        where.append("substr(l.created_at,1,10) >= date('now','localtime', ?)")
        params.append(f"-{int(days) - 1} days")
    w = " AND ".join(where)
    total = db.q1(f"SELECT COUNT(*) n FROM qa_logs l WHERE {w}", params)["n"]
    rows = db.q(f"""SELECT l.id, l.question, l.rewritten, l.outcome, l.cache_hit, l.top_score, l.prompt_tokens, l.completion_tokens,
                    l.latency_ms, l.ttft_ms, l.feedback, l.created_at, u.name user_name, d.name dept_name
                    FROM qa_logs l LEFT JOIN users u ON u.id=l.user_id LEFT JOIN departments d ON d.id=l.dept_id
                    WHERE {w} ORDER BY l.id DESC LIMIT ? OFFSET ?""", (*params, size, (page - 1) * size))
    return dict(total=total, items=rows)


@app.get("/api/logs/{log_id}")
def log_detail(log_id: int, ctx=Depends(need("log:view"))):
    l = db.q1("SELECT * FROM qa_logs WHERE id=?", (log_id,))
    if not l:
        raise HTTPException(404, "日志不存在")
    l.pop("qvec", None)

    def chunk_info(ids):
        if not ids:
            return []
        rows = db.q(f"SELECT c.id, c.section, d.title FROM chunks c JOIN documents d ON d.id=c.doc_id WHERE c.id IN ({','.join('?' * len(ids))})", ids)
        m = {r["id"]: r for r in rows}
        return [m.get(i, dict(id=i, title="（切片已删除）", section="")) for i in ids]

    l["allowed"] = chunk_info(db.loads(l["allowed"], []) or [])
    l["denied"] = chunk_info([d["chunk_id"] for d in db.loads(l["denied"], []) or []])
    l["citations"] = db.loads(l["citations"], [])
    for k in ("recalled", "cited"):
        l.pop(k, None)
    return l


# ---------------------------------------------------------------- 组织与权限

@app.get("/api/depts")
def depts(ctx=Depends(need("org:manage", "kb:acl", "gap:manage"))):
    rows = db.q("SELECT d.id, d.name, d.parent_id, (SELECT COUNT(*) FROM users u WHERE u.dept_id=d.id) users FROM departments d ORDER BY d.id")
    by_parent = {}
    for r in rows:
        by_parent.setdefault(r["parent_id"], []).append(r)

    def tree(pid):
        return [dict(r, children=tree(r["id"])) for r in by_parent.get(pid, [])]
    return dict(tree=tree(None), flat=rows)


class DeptIn(BaseModel):
    name: str
    parent_id: Optional[int] = None


@app.post("/api/depts")
def dept_create(body: DeptIn, ctx=Depends(need("org:manage"))):
    did = db.x("INSERT INTO departments (name, parent_id) VALUES (?,?)", (body.name.strip(), body.parent_id))
    db.audit(ctx["id"], "新增部门", did, body.name)
    return dict(id=did)


@app.put("/api/depts/{did}")
def dept_update(did: int, body: DeptIn, ctx=Depends(need("org:manage"))):
    if body.parent_id == did:
        raise HTTPException(400, "上级部门不能是自己")
    from .auth import dept_ancestors
    if body.parent_id and did in dept_ancestors(body.parent_id):
        raise HTTPException(400, "不能把部门移到自己的下级部门下")
    db.x("UPDATE departments SET name=?, parent_id=? WHERE id=?", (body.name.strip(), body.parent_id, did))
    db.audit(ctx["id"], "编辑部门", did, body.name)
    return dict(ok=True)


@app.delete("/api/depts/{did}")
def dept_delete(did: int, ctx=Depends(need("org:manage"))):
    if db.q1("SELECT 1 FROM departments WHERE parent_id=?", (did,)) or db.q1("SELECT 1 FROM users WHERE dept_id=?", (did,)):
        raise HTTPException(400, "部门下还有子部门或人员，不能删除")
    db.x("DELETE FROM departments WHERE id=?", (did,))
    db.x("DELETE FROM doc_acl WHERE kind='department' AND ref_id=?", (did,))
    db.audit(ctx["id"], "删除部门", did)
    retriever.invalidate()
    return dict(ok=True)


@app.get("/api/roles")
def roles(ctx=Depends(need("org:manage", "kb:acl"))):
    rows = db.q("SELECT r.id, r.code, r.name, r.permissions, (SELECT COUNT(*) FROM user_roles ur WHERE ur.role_id=r.id) users FROM roles r ORDER BY r.id")
    for r in rows:
        r["permissions"] = db.loads(r["permissions"], [])
    return rows


class RoleIn(BaseModel):
    name: str
    code: Optional[str] = None
    permissions: List[str] = []


@app.post("/api/roles")
def role_create(body: RoleIn, ctx=Depends(need("org:manage"))):
    perms = [p for p in body.permissions if p in PERMISSIONS]
    rid = db.x("INSERT INTO roles (code, name, permissions) VALUES (?,?,?)", (body.code or f"role_{db.now()[-8:].replace(':', '')}", body.name, db.dumps(perms)))
    db.audit(ctx["id"], "新增角色", rid, body.name)
    return dict(id=rid)


@app.put("/api/roles/{rid}")
def role_update(rid: int, body: RoleIn, ctx=Depends(need("org:manage"))):
    perms = [p for p in body.permissions if p in PERMISSIONS]
    r = db.q1("SELECT code FROM roles WHERE id=?", (rid,))
    if r and r["code"] == "sys_admin" and "org:manage" not in perms:
        raise HTTPException(400, "系统管理员角色必须保留“管理组织、用户与角色”权限，避免锁死")
    db.x("UPDATE roles SET name=?, permissions=? WHERE id=?", (body.name, db.dumps(perms), rid))
    db.audit(ctx["id"], "编辑角色权限", rid, perms)
    return dict(ok=True)


@app.delete("/api/roles/{rid}")
def role_delete(rid: int, ctx=Depends(need("org:manage"))):
    r = db.q1("SELECT code FROM roles WHERE id=?", (rid,))
    if r and r["code"] == "sys_admin":
        raise HTTPException(400, "系统管理员角色不能删除")
    db.x("DELETE FROM user_roles WHERE role_id=?", (rid,))
    db.x("DELETE FROM roles WHERE id=?", (rid,))
    db.x("DELETE FROM doc_acl WHERE kind='role' AND ref_id=?", (rid,))
    db.audit(ctx["id"], "删除角色", rid)
    retriever.invalidate()
    return dict(ok=True)


@app.get("/api/users")
def users(ctx=Depends(need("org:manage", "kb:acl", "log:view"))):
    rows = db.q("""SELECT u.id, u.username, u.name, u.title, u.dept_id, u.status, d.name dept_name FROM users u
                   LEFT JOIN departments d ON d.id=u.dept_id ORDER BY u.id""")
    for r in rows:
        r["roles"] = db.q("SELECT r.id, r.name FROM roles r JOIN user_roles ur ON ur.role_id=r.id WHERE ur.user_id=?", (r["id"],))
    return rows


class UserIn(BaseModel):
    username: Optional[str] = None
    name: str
    title: Optional[str] = ""
    dept_id: Optional[int] = None
    role_ids: List[int] = []
    status: Optional[str] = "active"
    password: Optional[str] = None


@app.post("/api/users")
def user_create(body: UserIn, ctx=Depends(need("org:manage"))):
    if not body.username:
        raise HTTPException(400, "用户名不能为空")
    if db.q1("SELECT 1 FROM users WHERE username=?", (body.username,)):
        raise HTTPException(400, "用户名已存在")
    uid = db.x("INSERT INTO users (username, name, password_hash, dept_id, title, status, created_at) VALUES (?,?,?,?,?,?,?)",
               (body.username, body.name, hash_password(body.password or "123456"), body.dept_id, body.title, body.status or "active", db.now()))
    for r in body.role_ids:
        db.x("INSERT OR IGNORE INTO user_roles (user_id, role_id) VALUES (?,?)", (uid, r))
    db.audit(ctx["id"], "新增用户", uid, body.username)
    return dict(id=uid)


@app.put("/api/users/{uid}")
def user_update(uid: int, body: UserIn, ctx=Depends(need("org:manage"))):
    db.x("UPDATE users SET name=?, title=?, dept_id=?, status=? WHERE id=?", (body.name, body.title, body.dept_id, body.status or "active", uid))
    db.x("DELETE FROM user_roles WHERE user_id=?", (uid,))
    for r in body.role_ids:
        db.x("INSERT OR IGNORE INTO user_roles (user_id, role_id) VALUES (?,?)", (uid, r))
    if body.password:
        db.x("UPDATE users SET password_hash=? WHERE id=?", (hash_password(body.password), uid))
    db.audit(ctx["id"], "编辑用户", uid, dict(dept=body.dept_id, roles=body.role_ids, status=body.status))
    return dict(ok=True)


@app.get("/api/audit")
def audit_logs(ctx=Depends(need("org:manage"))):
    return db.q("""SELECT a.id, a.action, a.target, a.detail, a.created_at, u.name user_name FROM audit_logs a
                   LEFT JOIN users u ON u.id=a.user_id ORDER BY a.id DESC LIMIT 200""")


# ---------------------------------------------------------------- 前端

if WEB.exists():
    app.mount("/", StaticFiles(directory=str(WEB), html=True), name="web")
