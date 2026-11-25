"""鉴权问答主链路。

  问题 → 多轮改写 → FAQ 缓存（命中且有权限则直出） → 混合检索 → 权限过滤
       → 判定：有权内容足够 → 拼提示词，流式生成，解析引用
               只有无权内容相关 → 权限缺失提示（不调用模型，不泄露内容）
               什么都没命中 → 记入知识缺口
       → 写问答日志（召回、过滤、引用、token、耗时），供看板和 FAQ 挖掘使用

以事件流的形式产出：meta / delta / citations / notice / done。
"""
import re
import time
import uuid

import numpy as np

from . import config, db, faq, gaps, llm
from .embedder import embed, to_blob
from .retriever import search

SYSTEM_PROMPT = """你是青禾优选电子商务有限公司的内部知识库助手，提问的是公司员工（客服、运营和各职能部门）。
只根据【参考资料】回答，不使用资料以外的知识，不编造数字、期限、金额和条款。
1. 每个关键结论后用 [编号] 标注出处，编号对应参考资料的序号，可以连写，如 [1][3]。
2. 先给结论，再列条件和例外；金额、期限、数量照资料原样给出数字和单位。
3. 资料里标注“已废止”的文件，以现行有效的文件为准；用户问的正是旧规则或新旧差异时，可以说明差异，并注明旧规则已废止。
4. 公司规则和法律法规都涉及时，先说公司规则，再给法规依据。
5. 参考资料不足以回答时，第一行只输出“【资料不足】”，第二行起说明缺少哪方面的信息，不要猜测。
6. 用简体中文，条理清楚，一般不超过 300 字；用户要求详细时可以展开。"""

REWRITE_PROMPT = """根据对话历史，把用户最新的问题改写成一个不依赖上下文、可以单独拿去检索的完整问题。
保留原问题里的数字、商品、人群等限定条件；如果最新问题本身已经完整，原样输出。只输出改写后的问题，不要解释。"""

EXPAND_PROMPT = """把员工的口语化问题改写成适合在公司制度、售后政策和法规文件里检索的书面说法：
补全省略的主体，把口语词换成制度文件常用的词（如“坏了、烂了”→“品质问题、腐烂破损”，“包邮”→“免运费门槛”，“报多少”→“报销标准”），
具体商品名后面补上所属类目（如“草莓”→“草莓（水果、生鲜）”）。只输出改写后的一句话，不要解释。"""

FOLLOWUP_HINT = re.compile(r"^(那|那么|如果|要是|还有|另外|它|这个|那个|这种|这样|呢|会员呢|PLUS)|呢[？?]?$|(它|这个|那个|上面|刚才|前面)")

DENIED_TEXT = ("这个问题涉及你当前无权访问的知识（归口部门：{depts}），为保护信息安全，无法提供相关内容。"
               "如确因工作需要，请联系归口部门或知识管理员申请权限。")
MARK_INSUFFICIENT = "【资料不足】"
GAP_TEXT = ("知识库里暂时没有能回答这个问题的资料，已记入知识缺口清单，知识管理员会补充。"
            "紧急情况请先咨询{hint}。")


def _history(session_id, turns=3):
    rows = db.q("SELECT role, content FROM messages WHERE session_id=? ORDER BY id DESC LIMIT ?", (session_id, turns * 2))
    rows.reverse()
    return [dict(role=r["role"], content=r["content"][:400]) for r in rows]


def rewrite(question, history):
    if not history:
        return question, None
    if llm.online():
        msgs = [dict(role="system", content=REWRITE_PROMPT)]
        hist = "\n".join(f"{'用户' if h['role'] == 'user' else '助手'}：{h['content'][:200]}" for h in history)
        msgs.append(dict(role="user", content=f"对话历史：\n{hist}\n\n最新问题：{question}"))
        try:
            text, usage = llm.chat(msgs, max_tokens=120)
            text = text.strip().strip("“”\"")
            return (text or question), usage
        except Exception:  # noqa: BLE001 —— 改写失败不影响主流程，退回规则改写
            pass
    if len(question) <= 14 or FOLLOWUP_HINT.search(question):
        last_user = next((h["content"] for h in reversed(history) if h["role"] == "user"), "")
        return f"{last_user} {question}", None
    return question, None


def expand(question):
    """低置信度时的二次检索：让模型把口语问题改写成制度文件里的说法再检索一次。"""
    try:
        text, usage = llm.chat([dict(role="system", content=EXPAND_PROMPT), dict(role="user", content=question)], max_tokens=120)
        return text.strip().strip("“”\"") or None, usage
    except Exception:  # noqa: BLE001
        return None, None


def _ref_label(c):
    bits = [x for x in (c.get("version"), f"{c['effective_date']} 生效" if c.get("effective_date") else None, c.get("status")) if x]
    return f"《{c['title']}》（{'，'.join(bits)}）" + (f" › {c['section']}" if c.get("section") else "")


def build_messages(question, hits, history):
    refs = "\n\n".join(f"[{i}] {_ref_label(c)}\n{c['text']}" for i, c in enumerate(hits, 1))
    msgs = [dict(role="system", content=SYSTEM_PROMPT)]
    msgs += history
    msgs.append(dict(role="user", content=f"【参考资料】\n{refs}\n\n【问题】{question}"))
    return msgs


def _citation(i, c):
    return dict(n=i, chunk_id=c["id"], doc_id=c["doc_id"], title=c["title"], section=c.get("section") or "",
                version=c.get("version") or "", status=c.get("status") or "", page=c.get("page"),
                text=c["text"], score=round(c["vec_score"], 3))


def _offline_answer(hits):
    lines = ["（离线模式：未配置大模型密钥，以下是检索到的原文摘录，按相关度排序。）"]
    for i, c in enumerate(hits[:3], 1):
        body = re.sub(r"\s+", " ", c["text"])[:220]
        lines.append(f"{i}. {_ref_label(c)}：{body} [{i}]")
    return "\n".join(lines)


def _depts_of(denied):
    names = []
    for c in denied:
        d = c.get("owner_dept") or "未登记"
        if d not in names:
            names.append(d)
    return "、".join(names[:3])


def answer_stream(ctx, question, session_id=None):
    t0 = time.time()
    question = question.strip()
    if not session_id:
        session_id = uuid.uuid4().hex[:16]
        db.x("INSERT INTO sessions (id, user_id, title, created_at, updated_at) VALUES (?,?,?,?,?)",
             (session_id, ctx["id"], question[:24], db.now(), db.now()))
    else:
        s = db.q1("SELECT user_id FROM sessions WHERE id=?", (session_id,))
        if not s or s["user_id"] != ctx["id"]:
            raise PermissionError("会话不存在或不属于当前用户")
    history = _history(session_id)
    rewritten, rw_usage = rewrite(question, history)
    pt = rw_usage["prompt_tokens"] if rw_usage else 0
    ct = rw_usage["completion_tokens"] if rw_usage else 0
    yield dict(event="meta", session_id=session_id, rewritten=rewritten if rewritten != question else "")

    qvec = embed([rewritten], is_query=True)[0]
    log = dict(session_id=session_id, user_id=ctx["id"], dept_id=ctx["dept_id"], question=question, rewritten=rewritten,
               recalled="[]", allowed="[]", denied="[]", cited="[]", cache_hit=0, faq_id=None, gap=0, top_score=0.0, qvec=to_blob(qvec))
    answer, citations, notice, ttft = "", [], "", None

    # 1) FAQ 缓存
    hit = faq.match(qvec, ctx)
    if hit:
        f, sim = hit
        answer = f["answer"]
        citations = db.loads(f.get("citations"), []) or []
        ttft = int((time.time() - t0) * 1000)
        for i in range(0, len(answer), 12):
            yield dict(event="delta", text=answer[i:i + 12])
        db.x("UPDATE faqs SET hits=hits+1 WHERE id=?", (f["id"],))
        log.update(cache_hit=1, faq_id=f["id"], top_score=sim, outcome="faq",
                   cited=db.dumps([dict(chunk_id=c.get("chunk_id"), doc_id=c.get("doc_id")) for c in citations]))
        yield dict(event="citations", items=citations, source="faq", faq_question=f["question"])
    else:
        res = search(rewritten, ctx, qvec=qvec)
        # 二次检索：有权内容的最高相似度落在阈值附近时，改写成书面说法再检索一次，取更好的一次
        denied_gap = max([c["vec_score"] for c in res["denied"]], default=0.0) - res["top_score"]
        if (llm.online() and res["top_score"] < config.RELEVANCE_THRESHOLD + config.EXPAND_MARGIN
                and denied_gap < config.DENIED_MARGIN):  # 明显是权限问题时不做二次检索
            exp, ex_usage = expand(rewritten)
            if ex_usage:
                pt += ex_usage["prompt_tokens"]
                ct += ex_usage["completion_tokens"]
            if exp:
                res2 = search(exp, ctx)
                yield dict(event="expand", query=exp, before=round(res["top_score"], 3), after=round(res2["top_score"], 3))
                if res2["top_score"] > res["top_score"] + 0.02:
                    res = res2
                    log["rewritten"] = rewritten = exp
        hits, denied = res["hits"], res["denied"]
        allowed_best = res["top_score"]
        denied_best = max([c["vec_score"] for c in denied], default=0.0)
        relevant = [c for c in hits if c["vec_score"] >= config.RELEVANCE_THRESHOLD * 0.9][: config.CONTEXT_K]
        log.update(top_score=allowed_best,
                   allowed=db.dumps([c["id"] for c in hits]),
                   denied=db.dumps([dict(chunk_id=c["id"], doc_id=c["doc_id"]) for c in denied]),
                   recalled=db.dumps([c["id"] for c in hits] + [c["id"] for c in denied]))
        # 有权内容不相关、只有无权内容相关 → 权限缺失提示，不调用模型
        only_denied = bool(denied) and (allowed_best < config.RELEVANCE_THRESHOLD or not relevant
                                        or denied_best - allowed_best >= config.DENIED_MARGIN)
        if only_denied:
            answer = DENIED_TEXT.format(depts=_depts_of(denied))
            ttft = int((time.time() - t0) * 1000)
            yield dict(event="delta", text=answer)
            log["outcome"] = "denied"
            yield dict(event="notice", level="denied", text=f"命中 {len(denied)} 条无权访问的内容，已全部过滤，未进入模型上下文。")
        elif allowed_best < config.RELEVANCE_THRESHOLD or not relevant:
            answer = GAP_TEXT.format(hint="客服组长或对应业务部门")
            ttft = int((time.time() - t0) * 1000)
            yield dict(event="delta", text=answer)
            log.update(outcome="gap", gap=1)
            gaps.record(question, qvec, ctx, allowed_best, hits[:1])
            yield dict(event="notice", level="gap", text=f"最高相似度 {allowed_best:.2f}，低于阈值 {config.RELEVANCE_THRESHOLD:.2f}，已记入知识缺口。")
        else:
            if llm.online():
                msgs = build_messages(question if rewritten == question else f"{question}（完整问题：{rewritten}）", relevant, history)
                parts, head, decided = [], "", False
                insufficient = False
                try:
                    for kind, v in llm.stream_chat(msgs):
                        if kind != "delta":
                            pt += v["prompt_tokens"]
                            ct += v["completion_tokens"]
                            continue
                        if ttft is None:
                            ttft = int((time.time() - t0) * 1000)
                        if not decided:
                            # 先攒几个字判断是不是“【资料不足】”开头，是的话不把标记本身推给前端
                            head += v
                            h = head.lstrip()
                            if MARK_INSUFFICIENT.startswith(h) and len(h) < len(MARK_INSUFFICIENT):
                                continue
                            decided = True
                            if h.startswith(MARK_INSUFFICIENT):
                                insufficient = True
                                v = h[len(MARK_INSUFFICIENT):].lstrip()
                            else:
                                v = head
                            if not v:
                                continue
                        parts.append(v)
                        yield dict(event="delta", text=v)
                    if not decided and head:
                        parts.append(head)
                        yield dict(event="delta", text=head)
                except Exception as e:  # noqa: BLE001
                    msg = f"\n\n（模型调用失败：{e}。以下为原文摘录。）\n" + _offline_answer(relevant)
                    parts.append(msg)
                    yield dict(event="delta", text=msg)
                answer = "".join(parts)
            else:
                insufficient = False
                answer = _offline_answer(relevant)
                ttft = int((time.time() - t0) * 1000)
                yield dict(event="delta", text=answer)
            used = sorted({int(n) for n in re.findall(r"\[(\d+)\]", answer) if 0 < int(n) <= len(relevant)})
            citations = [_citation(i, relevant[i - 1]) for i in used] if used else []
            if insufficient and denied:
                # 有权资料答不了、无权资料相关：按权限缺失处理，不记缺口
                log["outcome"] = "denied"
                msg = "\n\n" + DENIED_TEXT.format(depts=_depts_of(denied))
                answer += msg
                yield dict(event="delta", text=msg)
                yield dict(event="notice", level="denied", text=f"命中 {len(denied)} 条无权访问的内容，已全部过滤，未进入模型上下文。")
                denied, citations = [], []
            elif insufficient:
                msg = "\n\n" + GAP_TEXT.format(hint="客服组长或对应业务部门")
                answer += msg
                yield dict(event="delta", text=msg)
                citations = []
                log.update(outcome="gap", gap=1)
                gaps.record(question, qvec, ctx, allowed_best, relevant[:1])
                yield dict(event="notice", level="gap", text="模型判断资料不足以回答，已记入知识缺口。")
            else:
                log["outcome"] = "answered"
            log["cited"] = db.dumps([dict(chunk_id=c["chunk_id"], doc_id=c["doc_id"]) for c in citations])
            yield dict(event="citations", items=citations, source="rag")
            if denied and denied_best >= allowed_best - 0.05:
                notice = f"另有 {len(denied)} 条相关内容来自你无权访问的文档（归口部门：{_depts_of(denied)}），已过滤，未纳入回答。"
                yield dict(event="notice", level="partial", text=notice)

    latency = int((time.time() - t0) * 1000)
    log.update(answer=answer, citations=db.dumps(citations), prompt_tokens=pt, completion_tokens=ct, latency_ms=latency, ttft_ms=ttft or latency, created_at=db.now())
    cols = ", ".join(log)
    log_id = db.x(f"INSERT INTO qa_logs ({cols}) VALUES ({', '.join('?' for _ in log)})", tuple(log.values()))
    meta = dict(citations=citations, outcome=log["outcome"], log_id=log_id, notice=notice, cache_hit=log["cache_hit"])
    db.x("INSERT INTO messages (session_id, role, content, meta, created_at) VALUES (?,?,?,?,?)", (session_id, "user", question, None, db.now()))
    db.x("INSERT INTO messages (session_id, role, content, meta, created_at) VALUES (?,?,?,?,?)",
         (session_id, "assistant", answer, db.dumps(meta), db.now()))
    db.x("UPDATE sessions SET updated_at=? WHERE id=?", (db.now(), session_id))
    yield dict(event="done", log_id=log_id, outcome=log["outcome"], latency_ms=latency, ttft_ms=ttft or latency,
               prompt_tokens=pt, completion_tokens=ct, top_score=round(float(log["top_score"]), 3), cache_hit=log["cache_hit"])


def answer(ctx, question, session_id=None):
    """非流式版本，评测和脚本用。"""
    out = dict(text="", citations=[], notices=[])
    for ev in answer_stream(ctx, question, session_id):
        if ev["event"] == "delta":
            out["text"] += ev["text"]
        elif ev["event"] == "citations":
            out["citations"] = ev["items"]
        elif ev["event"] == "notice":
            out["notices"].append(ev)
        elif ev["event"] in ("meta", "done"):
            out.update({k: v for k, v in ev.items() if k != "event"})
    return out


def cosine(a, b):
    return float(np.dot(a, b))
