"""检索评测：75 道人工标注题，比较 仅关键词 / 仅向量 / 混合 三种召回方式的 Top-1、Top-3、Top-5 命中率和 MRR。

命中的判定（比只看文档更严）：Top-k 里有一个切片来自标注的文档，并且包含标注的关键内容（must 字段；
must_section=true 时要求出现在章节名里）。不做权限过滤，只评检索本身。

用法：python eval/eval_retrieval.py [--out eval/结果/retrieval.json]
"""
import argparse
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import config  # noqa: E402
from app.embedder import embed  # noqa: E402
from app.retriever import search  # noqa: E402

HERE = Path(__file__).resolve().parent


def is_hit(c, it):
    if c["title"] != it["doc"]:
        return False
    field = c["section"] if it.get("must_section") else c["text"] + c["section"]
    return it["must"] in field


def main():
    if hasattr(sys.stdout, "reconfigure"):  # Windows 终端或重定向到文件时按 UTF-8 输出中文和符号
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(HERE / "结果" / "retrieval.json"))
    args = ap.parse_args()
    items = [json.loads(l) for l in open(HERE / "retrieval_set.jsonl", encoding="utf-8") if l.strip()]
    qvecs = embed([it["q"] for it in items], is_query=True)
    report = dict(embed_model=config.EMBED_MODEL, n=len(items), modes={})
    for mode in ("bm25", "vector", "hybrid"):
        t0 = time.time()
        ranks, by_type, misses = [], defaultdict(list), []
        for it, qv in zip(items, qvecs):
            hits = search(it["q"], None, mode=mode, top_k=10, use_rerank=False, qvec=qv)["hits"]
            r = next((i + 1 for i, c in enumerate(hits) if is_hit(c, it)), None)
            ranks.append(r)
            by_type[it["type"]].append(r)
            if not r or r > 3:
                misses.append(dict(q=it["q"], doc=it["doc"], rank=r, top1=f"{hits[0]['title']} › {hits[0]['section']}" if hits else ""))
        n = len(ranks)
        m = dict(top1=sum(1 for r in ranks if r and r <= 1) / n, top3=sum(1 for r in ranks if r and r <= 3) / n,
                 top5=sum(1 for r in ranks if r and r <= 5) / n, mrr=sum(1 / r for r in ranks if r) / n,
                 ms_per_query=round((time.time() - t0) * 1000 / n, 1),
                 top3_by_type={k: round(sum(1 for r in v if r and r <= 3) / len(v), 3) for k, v in sorted(by_type.items())},
                 misses=misses)
        report["modes"][mode] = m
        print(f"{mode:<7} Top1 {m['top1']:.1%}  Top3 {m['top3']:.1%}  Top5 {m['top5']:.1%}  MRR {m['mrr']:.3f}  {m['ms_per_query']} ms/题")
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n混合检索 Top-3 未命中：")
    for x in report["modes"]["hybrid"]["misses"]:
        print(f"  [{x['rank']}] {x['q']}  → 期望《{x['doc']}》，实际第 1：{x['top1']}")


if __name__ == "__main__":
    main()
