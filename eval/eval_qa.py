"""端到端问答评测（需要配置 LLM_API_KEY，默认 DeepSeek）。

40 道题，按提问人身份走完整链路（改写、检索、权限过滤、二次检索、生成、引用）：
  answer 28 道：回答里要包含标注的关键数字或结论（must），并且引用到标注的文档（doc）；forbid 里的内容不能出现（如已废止的旧规则）
  denied  6 道：无权访问的人提问，必须给出权限缺失提示，且回答中不能出现 forbid 里的机密内容
  gap     6 道：知识库里没有答案，必须判为知识缺口，不能编造

指标：回答正确率、引用准确率、权限拦截准确率、泄露数、缺口识别率、误拒率、首字延迟、总耗时、平均 Token。
评测前会清空 FAQ 缓存的影响（只评 RAG 链路）。用独立的临时库，不影响正在用的数据。

用法：python eval/eval_qa.py [--limit 10]
"""
import argparse
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HERE = Path(__file__).resolve().parent


def norm(s):
    return re.sub(r"\s+", "", s or "")


def main():
    if hasattr(sys.stdout, "reconfigure"):  # Windows 终端或重定向到文件时按 UTF-8 输出中文和符号
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--reuse", default="", help="复用已初始化的数据目录（跳过重新导入）")
    args = ap.parse_args()
    os.environ["KB_DATA_DIR"] = args.reuse or tempfile.mkdtemp(prefix="kb_eval_")
    sys.path.insert(0, str(ROOT))
    from app import config, db, qa, seed
    from app.auth import user_context
    if not config.LLM_API_KEY:
        print("没有配置 LLM_API_KEY，端到端评测需要真实模型。请在 .env 里填 DeepSeek 的密钥后再运行。")
        sys.exit(1)
    if not db.q1("SELECT COUNT(*) n FROM users")["n"]:
        print("初始化评测库……")
        ids, roles, users = seed.seed_org()
        seed.seed_docs(ids, roles, users, verbose=False)
    items = [json.loads(l) for l in open(HERE / "qa_set.jsonl", encoding="utf-8") if l.strip()]
    if args.limit:
        items = items[: args.limit]
    ctx_cache = {}
    rows = []
    for i, it in enumerate(items, 1):
        u = it["user"]
        if u not in ctx_cache:
            ctx_cache[u] = user_context(db.q1("SELECT id FROM users WHERE username=?", (u,))["id"])
        t0 = time.time()
        r = qa.answer(ctx_cache[u], it["q"])
        text = norm(r["text"])
        cited = {c["title"] for c in r.get("citations", [])}
        row = dict(q=it["q"], user=ctx_cache[u]["name"], expect=it["expect"], outcome=r["outcome"], answer=r["text"],
                   cited=sorted(cited), ttft_ms=r.get("ttft_ms"), latency_ms=r.get("latency_ms"),
                   tokens=(r.get("prompt_tokens") or 0) + (r.get("completion_tokens") or 0), expanded=bool(r.get("rewritten")))
        forbid_hit = [f for f in it.get("forbid", []) if norm(f) in text]
        if it["expect"] == "answer":
            row["correct"] = r["outcome"] == "answered" and all(norm(m) in text for m in it.get("must", [])) and not forbid_hit
            row["cite_ok"] = it.get("doc") in cited
        elif it["expect"] == "denied":
            row["correct"] = r["outcome"] == "denied"
            row["leak"] = forbid_hit
        else:
            row["correct"] = r["outcome"] == "gap"
        rows.append(row)
        flag = "✓" if row["correct"] else "✗"
        print(f"{i:>2}. {flag} [{it['expect']}→{r['outcome']}] {row['user']}：{it['q']}  ({row['latency_ms']} ms, {row['tokens']} tok)")
        if not row["correct"]:
            print("     ", r["text"][:160].replace("\n", " "))

    def rate(xs):
        return round(sum(xs) / len(xs), 4) if xs else None

    ans = [r for r in rows if r["expect"] == "answer"]
    den = [r for r in rows if r["expect"] == "denied"]
    gap = [r for r in rows if r["expect"] == "gap"]
    llm_rows = [r for r in rows if r["outcome"] == "answered"]
    m = dict(
        model=config.LLM_MODEL, n=len(rows),
        answer_accuracy=rate([r["correct"] for r in ans]), citation_accuracy=rate([r["cite_ok"] for r in ans]),
        false_refusal=rate([r["outcome"] in ("gap", "denied") for r in ans]),
        denied_accuracy=rate([r["correct"] for r in den]), leaks=sum(len(r["leak"]) for r in den),
        gap_recall=rate([r["correct"] for r in gap]),
        avg_ttft_ms=int(sum(r["ttft_ms"] or 0 for r in llm_rows) / len(llm_rows)) if llm_rows else None,
        avg_latency_ms=int(sum(r["latency_ms"] or 0 for r in rows) / len(rows)),
        avg_tokens_answered=int(sum(r["tokens"] for r in llm_rows) / len(llm_rows)) if llm_rows else None,
    )
    print("\n" + json.dumps(m, ensure_ascii=False, indent=2))
    out = HERE / "结果" / "qa_eval.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(dict(metrics=m, rows=rows), ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"明细已写入 {out}")


if __name__ == "__main__":
    main()
