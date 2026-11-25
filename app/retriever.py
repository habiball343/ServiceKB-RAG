"""混合检索：BM25（jieba 分词）+ 向量，RRF 融合，可选重排；权限过滤在融合之后、截断之前做。

索引常驻内存：知识库规模在几千到几万切片时，numpy 矩阵乘和 BM25 都是毫秒级。
文档或切片有增删改时调用 invalidate()，下一次检索前重建。
"""
import math
import re
import threading
from collections import Counter

import jieba
import numpy as np

from . import config, db
from .auth import acl_cache, can_read
from .chunker import index_text
from .embedder import embed, from_blob, rerank, rerank_enabled

jieba.setLogLevel(60)
DOMAIN_WORDS = [
    "七天无理由", "七日无理由", "价保", "价格保护", "PLUS会员", "PLUS", "满减券", "无门槛券", "运费券", "品类券", "店铺券",
    "极速退款", "先行赔付", "先行赔偿", "保证金", "延保", "铜管", "生鲜", "冷链", "次日达", "偏远地区", "青禾钱包", "青禾豆",
    "以旧换新", "三包", "差旅", "住宿标准", "股权激励", "限制性股票", "期权", "绩效", "调薪", "职级", "年假", "病假",
    "工单", "质检", "补偿权限", "升级投诉", "12315", "发票", "增值税专用发票", "预售", "定金", "尾款", "秒杀", "清仓", "临期",
]
for w in DOMAIN_WORDS:
    jieba.add_word(w, freq=20000)
STOP = set("的 了 和 与 或 及 是 在 有 为 对 就 都 而 及其 等 被 把 吗 呢 吧 啊 怎么 怎样 如何 什么 哪些 多少 可以 能 能否 是否 请问 一下 我 你 他 她 它 我们 要 会 这 那 个 中 上 下 后 前".split())


def tokenize(text):
    toks = []
    for t in jieba.lcut_for_search(text.lower()):
        t = t.strip()
        if not t or t in STOP or re.fullmatch(r"[\W_]+", t):
            continue
        toks.append(t)
    return toks


class BM25:
    def __init__(self, docs, k1=1.5, b=0.75):
        self.k1, self.b = k1, b
        self.tfs = [Counter(d) for d in docs]
        self.lens = np.array([len(d) for d in docs], dtype=np.float32)
        self.avg = float(self.lens.mean()) if len(docs) else 1.0
        df = Counter()
        for tf in self.tfs:
            df.update(tf.keys())
        n = len(docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self.inverted = {}
        for i, tf in enumerate(self.tfs):
            for t in tf:
                self.inverted.setdefault(t, []).append(i)

    def scores(self, q):
        s = np.zeros(len(self.tfs), dtype=np.float32)
        for t in set(q):
            if t not in self.idf:
                continue
            idf = self.idf[t]
            for i in self.inverted[t]:
                f = self.tfs[i][t]
                s[i] += idf * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * self.lens[i] / self.avg))
        return s


class Index:
    def __init__(self):
        self.lock = threading.Lock()
        self.ready = False

    def build(self):
        rows = db.q("""SELECT c.id, c.doc_id, c.seq, c.section, c.kind, c.page, c.text, c.vec, d.title, d.status, d.version,
                              d.effective_date, d.category, d.owner_dept
                       FROM chunks c JOIN documents d ON d.id=c.doc_id
                       WHERE c.enabled=1 AND d.enabled=1 AND d.import_status='done'""")
        self.chunks = rows
        self.ids = [r["id"] for r in rows]
        self.bm25 = BM25([tokenize(index_text(r["title"], r)) for r in rows])
        vecs = [from_blob(r["vec"]) for r in rows if r["vec"]]
        self.mat = np.vstack(vecs) if vecs and len(vecs) == len(rows) else np.zeros((len(rows), 1), dtype=np.float32)
        for r in rows:
            r.pop("vec", None)
        self.ready = True

    def ensure(self):
        with self.lock:
            if not self.ready:
                self.build()


INDEX = Index()


def invalidate():
    INDEX.ready = False


def rrf(rank_lists, k=60):
    score = {}
    for ranks in rank_lists:
        for r, i in enumerate(ranks):
            score[i] = score.get(i, 0.0) + 1.0 / (k + r + 1)
    return sorted(score, key=lambda i: -score[i]), score


def search(query, ctx=None, mode="hybrid", recall_k=None, top_k=None, use_rerank=None, qvec=None):
    """返回 dict(hits=[允许访问的候选], denied=[命中但无权限的候选], top_score=允许候选的最高向量相似度)。

    mode: hybrid | bm25 | vector
    ctx 为 None 时不做权限过滤（只用于评测检索本身）。
    """
    INDEX.ensure()
    recall_k = recall_k or config.RECALL_K
    top_k = top_k or config.CANDIDATE_K
    n = len(INDEX.chunks)
    if n == 0:
        return dict(hits=[], denied=[], top_score=0.0)

    if qvec is None:
        qvec = embed([query], is_query=True)[0]
    vec_scores = INDEX.mat @ qvec if INDEX.mat.shape[1] == qvec.shape[0] else np.zeros(n, dtype=np.float32)
    bm_scores = INDEX.bm25.scores(tokenize(query))

    lists = []
    if mode in ("hybrid", "bm25"):
        order = np.argsort(-bm_scores)[:recall_k]
        lists.append([int(i) for i in order if bm_scores[i] > 0])
    if mode in ("hybrid", "vector"):
        lists.append([int(i) for i in np.argsort(-vec_scores)[:recall_k]])
    fused, fscore = rrf(lists)

    acl = acl_cache() if ctx is not None else None
    hits, denied = [], []
    for i in fused:
        c = dict(INDEX.chunks[i], vec_score=float(vec_scores[i]), bm25=float(bm_scores[i]), rrf=fscore[i])
        if ctx is not None and not can_read(acl.get(c["doc_id"], []), ctx):
            denied.append(c)
            continue
        hits.append(c)

    use_rerank = rerank_enabled() if use_rerank is None else use_rerank
    pool = hits[: max(top_k * 2, 16)]
    if use_rerank and pool:
        scores = rerank(query, [index_text(c["title"], c) for c in pool])
        if scores is not None:
            for c, s in zip(pool, scores):
                c["rerank"] = s
            pool.sort(key=lambda c: -c["rerank"])
    hits = pool[:top_k]
    # 有效文档优先于已废止文档（同等相关时），已废止文档仍保留，用于回答版本差异
    hits.sort(key=lambda c: (c["status"] == "已废止", -c.get("rerank", c["rrf"])))
    top_score = max([c["vec_score"] for c in hits], default=0.0)
    relevant_denied = [c for c in denied if c["vec_score"] >= config.DENIED_MIN][:top_k]
    return dict(hits=hits, denied=relevant_denied, top_score=top_score, qvec=qvec)
