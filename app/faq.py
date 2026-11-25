"""FAQ 沉淀：从历史问答挖掘高频问题 → 推荐候选 → 人工审核发布 → 写入缓存，同类问题直接命中。

聚类用问题向量做贪心单遍聚类（与簇中心相似度达到阈值即并入），规模在几万条以内足够快，
而且结果稳定、可解释：审核人能看到簇里每一种问法。
"""
import numpy as np

from . import config, db
from .auth import acl_cache, can_read
from .embedder import embed, from_blob, to_blob

_cache = {"ver": None, "rows": [], "mat": None, "owner": []}


def _load():
    """把每条 FAQ 的标准问法和全部历史问法都展开成一行向量，任一问法相似即可命中。"""
    ver = db.q1("SELECT COUNT(*) n, COALESCE(MAX(id),0) m, COALESCE(SUM(enabled),0) e FROM faqs")
    key = (ver["n"], ver["m"], ver["e"], _cache.get("bump"))
    if _cache["ver"] != key:
        rows = db.q("SELECT id, question, answer, doc_ids, citations, vec, vecs FROM faqs WHERE enabled=1 AND vec IS NOT NULL")
        mats, owner = [], []
        for i, r in enumerate(rows):
            v = from_blob(r["vec"])
            mats.append(v[None, :])
            owner.append(i)
            if r["vecs"]:
                extra = from_blob(r["vecs"]).reshape(-1, v.shape[0])
                mats.append(extra)
                owner += [i] * len(extra)
        _cache.update(rows=rows, mat=np.vstack(mats) if mats else None, owner=owner, ver=key)
    return _cache["rows"], _cache["mat"]


def invalidate():
    _cache["bump"] = (_cache.get("bump") or 0) + 1


def match(qvec, ctx, threshold=None):
    """命中缓存的条件：与已发布 FAQ 的问题相似度达到阈值，且提问人有权读取该 FAQ 引用的全部文档。"""
    threshold = config.FAQ_HIT_THRESHOLD if threshold is None else threshold
    rows, mat = _load()
    if mat is None or mat.shape[1] != qvec.shape[0]:
        return None
    sims = mat @ qvec
    acl = acl_cache()
    tried = set()
    for i in np.argsort(-sims)[:10]:
        if sims[i] < threshold:
            break
        k = _cache["owner"][int(i)]
        if k in tried:
            continue
        tried.add(k)
        f = rows[k]
        doc_ids = db.loads(f["doc_ids"], []) or []
        if all(can_read(acl.get(d, []), ctx) for d in doc_ids):
            return dict(f), float(sims[i])
    return None


def _faq_faq_mat():
    rows, mat = _load()
    return mat


INTENT_PROMPT = """下面是员工向公司知识库提过的问题（带编号）。请把问的是同一件事、可以用同一条标准答案回答的问题归为一组。
要求：
1. 只按“要解决的问题”归组，不按用词归组。例如“草莓压坏了能退吗”和“活虾送到死了能赔吗”都属于“生鲜商品到货有品质问题怎么申请售后”；
   而“退款多久到账”是另一件事。
2. 每组给一个标准问法（简洁、完整、不带个人情境）。
3. 每个编号只能出现在一个组里；和其他问题都不同的单独成组。
只输出 JSON 数组，格式：[{"standard": "标准问法", "ids": [编号, ...]}]"""


def _llm_groups(questions):
    """用大模型做意图归组。返回 [(标准问法, [问题下标])]；失败返回 None，退回向量聚类。"""
    import json
    import re

    from . import llm
    if not llm.online():
        return None
    out = []
    for start in range(0, len(questions), 150):
        part = questions[start:start + 150]
        lines = "\n".join(f"{i}. {q}" for i, q in enumerate(part))
        try:
            text, _ = llm.chat([dict(role="system", content=INTENT_PROMPT), dict(role="user", content=lines)], max_tokens=4000)
            m = re.search(r"\[.*\]", text, re.S)
            groups = json.loads(m.group(0))
        except Exception:  # noqa: BLE001
            return None
        seen = set()
        for g in groups:
            ids = [int(i) for i in g.get("ids", []) if isinstance(i, (int, str)) and str(i).isdigit() and int(i) < len(part) and int(i) not in seen]
            seen.update(ids)
            if ids:
                out.append((str(g.get("standard") or part[ids[0]]).strip(), [start + i for i in ids]))
        for i in range(len(part)):
            if i not in seen:
                out.append((part[i], [start + i]))
    return out


def _vector_groups(vecs, threshold):
    """离线兜底：平均链接的单遍聚类（与簇内全部成员的平均相似度达到阈值才并入，避免链式漂移）。"""
    groups = []
    for i, v in enumerate(vecs):
        best, best_s = None, -1.0
        for g in groups:
            s = float(np.mean(vecs[g] @ v))
            if s > best_s:
                best, best_s = g, s
        if best is not None and best_s >= threshold:
            best.append(i)
        else:
            groups.append([i])
    return groups


def mine(days=30, min_count=None, threshold=None, user_id=None):
    """挖掘高频问题。

    1. 取时间范围内“知识库正常回答”的日志（FAQ 命中、权限拦截、缺口不算）；
    2. 按问题去重，交给大模型做意图归组（同一件事、同一条标准答案归一组）；未配置模型时用问题向量聚类兜底；
    3. 组内累计提问次数达到 min_count 的，生成候选 FAQ：标准问法、全部问法、引用最多的那次回答作为初稿；
    4. 已被发布 FAQ 覆盖、或已有待审候选的组只更新计数，不重复推荐。
    """
    min_count = min_count or config.FAQ_MIN_COUNT
    threshold = threshold or config.FAQ_CLUSTER_THRESHOLD
    logs = db.q("""SELECT id, question, rewritten, answer, citations, top_score, qvec FROM qa_logs
                   WHERE outcome='answered' AND cache_hit=0 AND created_at >= datetime('now','localtime', ?)
                   ORDER BY id""", (f"-{int(days)} days",))
    if not logs:
        return dict(created=0, updated=0, clusters=0, logs=0, method="none")
    # 提问时已算过问题向量并写进日志，这里直接复用；缺失的（旧数据）再补算
    missing = [i for i, l in enumerate(logs) if not l["qvec"]]
    if missing:
        extra = embed([logs[i]["rewritten"] or logs[i]["question"] for i in missing], is_query=True)
        for i, v in zip(missing, extra):
            logs[i]["qvec"] = to_blob(v)
    distinct = []
    by_q = {}
    for i, l in enumerate(logs):
        q = l["question"].strip()
        if q not in by_q:
            by_q[q] = []
            distinct.append(q)
        by_q[q].append(i)
    dvec = np.vstack([from_blob(logs[by_q[q][0]]["qvec"]) for q in distinct])

    llm_groups = _llm_groups(distinct)
    method = "llm" if llm_groups is not None else "vector"
    if llm_groups is None:
        llm_groups = [(None, g) for g in _vector_groups(dvec, threshold)]

    faq_mat = _faq_faq_mat()
    cands = db.q("SELECT id, status, vec FROM faq_candidates WHERE status IN ('pending','published') AND vec IS NOT NULL")
    created = updated = big = 0
    for standard, qidx in llm_groups:
        mem = [i for qi in qidx for i in by_q[distinct[qi]]]
        if len(mem) < min_count:
            continue
        big += 1
        # 问法按出现次数排序；标准问法缺省取出现最多的那个
        variants = sorted({distinct[qi] for qi in qidx}, key=lambda q: -len(by_q[q]))
        question = standard or variants[0]
        cen = dvec[qidx].mean(axis=0)
        cen = cen / (np.linalg.norm(cen) or 1)
        qv = embed([question], is_query=True)[0]
        if faq_mat is not None and faq_mat.shape[1] == qv.shape[0] and float(np.max(faq_mat @ qv)) >= config.FAQ_HIT_THRESHOLD:
            continue
        best = max(mem, key=lambda i: (len(db.loads(logs[i]["citations"], []) or []), logs[i]["top_score"] or 0))
        cits = db.loads(logs[best]["citations"], []) or []
        doc_ids = sorted({c["doc_id"] for c in cits})
        conf = float(np.mean([logs[i]["top_score"] or 0 for i in mem]))
        existing = None
        for c in cands:
            v = from_blob(c["vec"])
            if v.shape == qv.shape and float(v @ qv) >= max(threshold, 0.85):
                existing = c
                break
        if existing:
            if existing["status"] == "pending":
                db.x("UPDATE faq_candidates SET count=?, variants=?, confidence=?, log_ids=? WHERE id=?",
                     (len(mem), db.dumps(variants[:20]), conf, db.dumps([logs[i]["id"] for i in mem]), existing["id"]))
                updated += 1
            continue
        db.x("""INSERT INTO faq_candidates (question, variants, count, answer, doc_ids, citations, log_ids, vec, confidence, status, created_at)
                VALUES (?,?,?,?,?,?,?,?,?, 'pending', ?)""",
             (question, db.dumps(variants[:20]), len(mem), logs[best]["answer"], db.dumps(doc_ids), db.dumps(cits),
              db.dumps([logs[i]["id"] for i in mem]), to_blob(qv), conf, db.now()))
        created += 1
    db.audit(user_id, "挖掘FAQ", "", dict(logs=len(logs), distinct=len(distinct), groups=len(llm_groups), method=method, created=created, updated=updated))
    return dict(created=created, updated=updated, clusters=big, logs=len(logs), distinct=len(distinct), method=method)


def publish(cand_id, question, answer, user_id):
    c = db.q1("SELECT * FROM faq_candidates WHERE id=?", (cand_id,))
    if not c:
        raise KeyError(cand_id)
    question = (question or c["question"]).strip()
    answer = (answer or c["answer"]).strip()
    vec = embed([question], is_query=True)[0]
    variants = [v for v in (db.loads(c["variants"], []) or []) if v != question]
    vecs = embed(variants, is_query=True) if variants else None
    fid = db.x("""INSERT INTO faqs (question, answer, doc_ids, citations, variants, vecs, candidate_id, vec, created_by, created_at)
                  VALUES (?,?,?,?,?,?,?,?,?,?)""", (question, answer, c["doc_ids"], c["citations"], db.dumps(variants),
                                                    to_blob(vecs) if vecs is not None else None, cand_id, to_blob(vec), user_id, db.now()))
    db.x("UPDATE faq_candidates SET status='published', question=?, answer=?, reviewed_by=?, reviewed_at=? WHERE id=?",
         (question, answer, user_id, db.now(), cand_id))
    db.audit(user_id, "发布FAQ", fid, question)
    invalidate()
    return fid


def reject(cand_id, user_id):
    db.x("UPDATE faq_candidates SET status='rejected', reviewed_by=?, reviewed_at=? WHERE id=?", (user_id, db.now(), cand_id))
    db.audit(user_id, "驳回FAQ候选", cand_id)


def create_manual(question, answer, user_id, doc_ids=None):
    vec = embed([question], is_query=True)[0]
    fid = db.x("INSERT INTO faqs (question, answer, doc_ids, citations, vec, created_by, created_at) VALUES (?,?,?,?,?,?,?)",
               (question.strip(), answer.strip(), db.dumps(doc_ids or []), "[]", to_blob(vec), user_id, db.now()))
    db.audit(user_id, "新增FAQ", fid, question)
    invalidate()
    return fid


def update_faq(fid, fields, user_id):
    sets = {k: v for k, v in fields.items() if k in ("question", "answer", "enabled")}
    if "question" in sets:
        sets["vec"] = to_blob(embed([sets["question"]], is_query=True)[0])
    if sets:
        db.x(f"UPDATE faqs SET {', '.join(f'{k}=?' for k in sets)} WHERE id=?", (*sets.values(), fid))
    db.audit(user_id, "编辑FAQ", fid, {k: v for k, v in fields.items() if k != "vec"})
    invalidate()


def delete_faq(fid, user_id):
    db.x("DELETE FROM faqs WHERE id=?", (fid,))
    db.audit(user_id, "删除FAQ", fid)
    invalidate()
