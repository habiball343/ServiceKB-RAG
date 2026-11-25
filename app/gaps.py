"""知识缺口：检索未命中（最高相似度低于阈值）或模型判断资料不足的问题。

相似的问题合并成一条缺口，累计频次、记录各种问法、提问部门和最高相似度；
知识管理员可以把缺口转成补充任务（指派部门、备注），补完后标记已解决。
"""
import numpy as np

from . import config, db
from .embedder import from_blob, to_blob

STATUS = {"open": "待处理", "task": "已转任务", "resolved": "已解决", "ignored": "已忽略"}


def record(question, qvec, ctx, score, nearest=None):
    rows = db.q("SELECT id, vec, variants, count, dept_ids, max_score FROM gaps WHERE status IN ('open','task') AND vec IS NOT NULL")
    best, best_sim = None, 0.0
    for r in rows:
        v = from_blob(r["vec"])
        if v.shape != qvec.shape:
            continue
        s = float(v @ qvec)
        if s > best_sim:
            best, best_sim = r, s
    cat = nearest[0].get("category") if nearest else None
    if best and best_sim >= config.GAP_MERGE_THRESHOLD:
        variants = db.loads(best["variants"], []) or []
        if question not in variants:
            variants.append(question)
        depts = set(db.loads(best["dept_ids"], []) or [])
        if ctx.get("dept_id"):
            depts.add(ctx["dept_id"])
        db.x("UPDATE gaps SET count=count+1, variants=?, dept_ids=?, max_score=?, last_asked=? WHERE id=?",
             (db.dumps(variants[-20:]), db.dumps(sorted(depts)), max(best["max_score"] or 0, score), db.now(), best["id"]))
        return best["id"]
    return db.x("""INSERT INTO gaps (question, variants, count, dept_ids, max_score, suggested_category, status, vec, first_asked, last_asked)
                   VALUES (?,?,1,?,?,?, 'open', ?, ?, ?)""",
                (question, db.dumps([question]), db.dumps([ctx["dept_id"]] if ctx.get("dept_id") else []), score,
                 cat or "未分类", to_blob(np.asarray(qvec, dtype=np.float32)), db.now(), db.now()))


def update(gap_id, status=None, task_note=None, assignee_dept=None, user_id=None):
    sets = {}
    if status:
        if status not in STATUS:
            raise ValueError("未知状态")
        sets["status"] = status
    if task_note is not None:
        sets["task_note"] = task_note
    if assignee_dept is not None:
        sets["assignee_dept"] = assignee_dept
    sets["handled_by"] = user_id
    db.x(f"UPDATE gaps SET {', '.join(f'{k}=?' for k in sets)} WHERE id=?", (*sets.values(), gap_id))
    db.audit(user_id, "处理知识缺口", gap_id, {k: v for k, v in sets.items()})
