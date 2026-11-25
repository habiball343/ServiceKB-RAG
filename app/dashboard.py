"""运营看板：所有数字都直接从 qa_logs 现算，与“问答日志”页面同一口径，保证对得上。

口径：
  访问次数 PV   = 时间范围内的提问次数（qa_logs 行数）
  独立人数 UV   = 时间范围内提过问的不同用户数
  Token 消耗    = prompt_tokens + completion_tokens（改写和回答两次调用都计入；FAQ 命中、权限拦截、缺口为 0）
  响应时间      = 从收到问题到回答结束的总耗时；首字延迟 = 到第一个字输出的耗时
  常见问题榜    = 按问题向量聚类（相似度 ≥ 0.80 归为一类）后的频次排行
  知识热度榜    = 文档被回答引用的次数
"""
from datetime import date, timedelta

import numpy as np

from . import db
from .embedder import from_blob

HOT_SIM = 0.80


def _range(days):
    start = (date.today() - timedelta(days=days - 1)).isoformat()
    return start, [(date.today() - timedelta(days=i)).isoformat() for i in range(days - 1, -1, -1)]


def hot_questions(rows, top=10):
    vecs, items = [], []
    for r in rows:
        if r["qvec"]:
            vecs.append(from_blob(r["qvec"]))
            items.append(r)
    if not vecs:
        return []
    m = np.vstack(vecs)
    cents, groups = [], []
    for i, v in enumerate(m):
        if cents:
            sims = np.array([float(c @ v) for c in cents])
            j = int(np.argmax(sims))
            if sims[j] >= HOT_SIM:
                groups[j].append(i)
                c = m[groups[j]].mean(axis=0)
                cents[j] = c / (np.linalg.norm(c) or 1)
                continue
        cents.append(v.copy())
        groups.append([i])
    out = []
    for c, g in sorted(zip(cents, groups), key=lambda x: -len(x[1]))[:top]:
        rep = items[g[int(np.argmax(m[g] @ c))]]["question"]
        outcomes = {}
        for i in g:
            o = items[i]["outcome"]
            outcomes[o] = outcomes.get(o, 0) + 1
        out.append(dict(question=rep, count=len(g), variants=len({items[i]["question"] for i in g}), outcomes=outcomes))
    return out


def stats(days=7):
    days = max(1, min(int(days), 90))
    start, dates = _range(days)
    rows = db.q("""SELECT id, user_id, dept_id, question, outcome, cache_hit, prompt_tokens, completion_tokens, latency_ms, ttft_ms,
                          cited, qvec, substr(created_at,1,10) d FROM qa_logs WHERE substr(created_at,1,10) >= ? ORDER BY id""", (start,))
    by_day = {d: [] for d in dates}
    for r in rows:
        if r["d"] in by_day:
            by_day[r["d"]].append(r)

    def p95(xs):
        return int(np.percentile(xs, 95)) if xs else 0

    series = []
    for d in dates:
        rs = by_day[d]
        lat = [r["latency_ms"] or 0 for r in rs]
        llm_rs = [r for r in rs if r["outcome"] == "answered"]
        series.append(dict(date=d, pv=len(rs), uv=len({r["user_id"] for r in rs}),
                           prompt_tokens=sum(r["prompt_tokens"] or 0 for r in rs), completion_tokens=sum(r["completion_tokens"] or 0 for r in rs),
                           avg_latency=int(np.mean(lat)) if lat else 0, p95_latency=p95(lat),
                           avg_ttft=int(np.mean([r["ttft_ms"] or 0 for r in llm_rs])) if llm_rs else 0,
                           cache_hits=sum(r["cache_hit"] for r in rs)))
    outcomes = {}
    for r in rows:
        outcomes[r["outcome"]] = outcomes.get(r["outcome"], 0) + 1
    doc_cnt = {}
    for r in rows:
        for c in db.loads(r["cited"], []) or []:
            if c.get("doc_id"):
                doc_cnt[c["doc_id"]] = doc_cnt.get(c["doc_id"], 0) + 1
    titles = {d["id"]: d for d in db.q("SELECT id, title, category FROM documents")}
    hot_docs = [dict(doc_id=k, title=titles.get(k, {}).get("title", f"已删除 #{k}"), category=titles.get(k, {}).get("category", ""), count=v)
                for k, v in sorted(doc_cnt.items(), key=lambda x: -x[1])[:10]]
    depts = {d["id"]: d["name"] for d in db.q("SELECT id, name FROM departments")}
    dept_cnt = {}
    for r in rows:
        k = depts.get(r["dept_id"], "未知")
        dept_cnt[k] = dept_cnt.get(k, 0) + 1
    lat_all = [r["latency_ms"] or 0 for r in rows]
    ans = [r for r in rows if r["outcome"] == "answered"]
    totals = dict(
        pv=len(rows), uv=len({r["user_id"] for r in rows}),
        docs=db.q1("SELECT COUNT(*) n FROM documents WHERE import_status='done'")["n"],
        enabled_docs=db.q1("SELECT COUNT(*) n FROM documents WHERE import_status='done' AND enabled=1")["n"],
        chunks=db.q1("SELECT COUNT(*) n FROM chunks c JOIN documents d ON d.id=c.doc_id WHERE c.enabled=1 AND d.enabled=1")["n"],
        faqs=db.q1("SELECT COUNT(*) n FROM faqs WHERE enabled=1")["n"],
        faq_pending=db.q1("SELECT COUNT(*) n FROM faq_candidates WHERE status='pending'")["n"],
        gaps_open=db.q1("SELECT COUNT(*) n FROM gaps WHERE status IN ('open','task')")["n"],
        tokens=sum((r["prompt_tokens"] or 0) + (r["completion_tokens"] or 0) for r in rows),
        avg_latency=int(np.mean(lat_all)) if lat_all else 0, p95_latency=p95(lat_all),
        avg_ttft=int(np.mean([r["ttft_ms"] or 0 for r in ans])) if ans else 0,
        cache_hit_rate=round(sum(r["cache_hit"] for r in rows) / len(rows), 4) if rows else 0,
    )
    return dict(days=days, start=start, totals=totals, series=series, outcomes=outcomes,
                hot_questions=hot_questions(rows), hot_docs=hot_docs,
                depts=[dict(name=k, count=v) for k, v in sorted(dept_cnt.items(), key=lambda x: -x[1])])
