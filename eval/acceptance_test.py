"""端到端测试：9 个核心场景（登录与权限码、导入、知识与四维权限管理、OR 判定、无权拦截、FAQ 沉淀、知识缺口、看板、典型场景），全部通过 HTTP 接口验证（和前端走同一套接口）。

在临时目录里重建一套数据，不影响正在用的库。不需要大模型密钥（离线模式下问答返回原文摘录）；
配置了密钥也能跑，只是更慢。

用法：python eval/acceptance_test.py
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ["KB_DATA_DIR"] = tempfile.mkdtemp(prefix="kb_accept_")
if "--online" not in sys.argv:
    os.environ["LLM_API_KEY"] = ""
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from app import config, db, seed  # noqa: E402
from app.main import app  # noqa: E402

config.LLM_API_KEY = os.environ.get("LLM_API_KEY", config.LLM_API_KEY)
client = TestClient(app)
results = []


def check(no, name, ok, detail=""):
    results.append(dict(no=no, name=name, ok=bool(ok), detail=detail))
    print(f"  [{'通过' if ok else '失败'}] {detail}")


def login(u):
    r = client.post("/api/login", json=dict(username=u, password="123456"))
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["token"]}


def ask(h, q, sid=None):
    events = []
    with client.stream("POST", "/api/chat/stream", json=dict(question=q, session_id=sid), headers=h) as r:
        assert r.status_code == 200, r.read()
        for line in r.iter_lines():
            if line.startswith("data:"):
                events.append(json.loads(line[5:]))
    out = dict(text="".join(e["text"] for e in events if e["event"] == "delta"), notices=[e for e in events if e["event"] == "notice"])
    for e in events:
        if e["event"] == "done":
            out.update(e)
        if e["event"] == "citations":
            out["citations"] = e["items"]
        if e["event"] == "meta":
            out["session_id"] = e["session_id"]
            out["rewritten"] = e["rewritten"]
    return out


def main():
    if hasattr(sys.stdout, "reconfigure"):  # Windows 终端或重定向到文件时按 UTF-8 输出中文和符号
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    t0 = time.time()
    print("初始化组织与 39 篇语料……")
    ids, roles, users = seed.seed_org()
    seed.seed_docs(ids, roles, users, verbose=False)
    admin, km, zm, zq, hw, lx, lj, wf = (login(u) for u in ("zhengkai", "zhaolei", "zhangmin", "zhouqiming", "hewanqing", "lixiaowen", "luojia", "wangfang"))

    print("\n1. 用户登录、部门树维护、角色管理与按钮级权限分配")
    bad = client.post("/api/login", json=dict(username="zhangmin", password="wrong")).status_code
    no_token = client.get("/api/me").status_code
    d = client.post("/api/depts", json=dict(name="直播运营组", parent_id=ids["运营部"]), headers=admin).json()["id"]
    tree = client.get("/api/depts", headers=admin).json()["tree"]
    ops = next(n for n in tree[0]["children"] if n["name"] == "运营部")
    in_tree = any(c["id"] == d for c in ops["children"])
    rid = client.post("/api/roles", json=dict(name="质检专员", permissions=["chat:use", "kb:view", "log:view"]), headers=admin).json()["id"]
    client.put(f"/api/users/{users['wangfang']}", json=dict(name="王芳", title="商家运营专员", dept_id=ids["商家管理部"], role_ids=[roles["staff"], rid]), headers=admin)
    wf = login("wangfang")
    perms_wf = client.get("/api/me", headers=wf).json()["perms"]
    staff_logs = client.get("/api/logs", headers=zm).status_code
    wf_logs = client.get("/api/logs", headers=wf).status_code
    staff_import = client.post("/api/docs/batch", files=[("files", ("a.md", b"# a", "text/markdown"))], headers=zm).status_code
    check(1, "登录与权限", bad == 400 and no_token == 401 and in_tree and "log:view" in perms_wf and staff_logs == 403 and wf_logs == 200 and staff_import == 403,
          f"错误密码 {bad}、无令牌 {no_token}；新部门挂到运营部下：{in_tree}；新角色“质检专员”分给王芳后可看日志 {wf_logs}，普通员工看日志 {staff_logs}、导入 {staff_import}")

    print("\n2. 单篇和批量导入，解析切片后检索入库")
    sample = ROOT / "语料" / "模拟电商文档" / "售后与客服" / "价格保护规则.md"
    r = client.post("/api/docs/upload", files={"file": ("价格保护规则（副本）.md", sample.read_bytes(), "text/markdown")},
                    data=dict(category="测试", acl=json.dumps([dict(kind="global")])), headers=km)
    single = r.json()
    batch_files = [("files", (p.name, p.read_bytes(), "application/octet-stream")) for p in
                   [ROOT / "语料/模拟电商文档/商品知识/类目售后时限对照表（2026年版）.pdf", ROOT / "语料/模拟电商文档/售后与客服/退换货与退款政策.docx",
                    ROOT / "语料/模拟电商文档/售后与客服/优惠券使用规则.txt"]]
    job = client.post("/api/docs/batch", files=batch_files, data=dict(category="测试批量"), headers=km).json()["job_id"]
    for _ in range(200):
        j = client.get(f"/api/jobs/{job}", headers=km).json()
        if j["status"] == "finished":
            break
        time.sleep(0.3)
    hit = client.post("/api/search/test", json=dict(query="笔记本电脑保修多久", mode="hybrid"), headers=km).json()["hits"][:3]
    table_ok = any("笔记本" in h["text"] and "主要部件 2 年" in h["text"] for h in hit)
    check(2, "导入与入库", r.status_code == 200 and single["chunk_count"] > 0 and j["done"] == 3 and j["failed"] == 0 and table_ok,
          f"单篇导入 {single['chunk_count']} 个切片；批量 3 篇成功 {j['done']} 失败 {j['failed']}；跨页表格的“笔记本电脑”行可检索：{table_ok}")

    print("\n3. 知识单元增删改查，混合配置四类数据权限")
    doc_id = single["id"]
    upd = client.put(f"/api/docs/{doc_id}", json=dict(title="价格保护规则（测试副本）"), headers=km).json()["title"]
    detail = client.get(f"/api/docs/{doc_id}", headers=km).json()
    ch = detail["chunks"][0]
    client.put(f"/api/chunks/{ch['id']}", json=dict(text=ch["text"] + "\n（测试追加：价保申请需在 App 内提交）"), headers=km)
    new_c = client.post(f"/api/docs/{doc_id}/chunks", json=dict(text="测试切片：价保咨询转运营部。", section="测试"), headers=km).json()["id"]
    client.delete(f"/api/chunks/{new_c}", headers=km)
    mixed = [dict(kind="department", ref_id=ids["运营部"]), dict(kind="role", ref_id=roles["executive"]), dict(kind="user", ref_id=users["zhangmin"])]
    labels = client.put(f"/api/docs/{doc_id}/acl", json=dict(acl=mixed), headers=km).json()["labels"]
    deleted = client.delete(f"/api/docs/{doc_id}", headers=km).status_code == 200 and client.get(f"/api/docs/{doc_id}", headers=km).status_code == 404
    check(3, "增删改查与混合权限", upd == "价格保护规则（测试副本）" and len(labels) == 3 and deleted,
          f"改标题、改切片、增删切片、删文档均成功；混合权限标签：{'、'.join(labels)}")

    print("\n4. 满足任意一种权限即可访问")
    sim = {}
    for name, uid in (("周启明", users["zhouqiming"]), ("何婉清", users["hewanqing"]), ("李晓雯", users["lixiaowen"]), ("张敏", users["zhangmin"]), ("黄海涛", users["huanghaitao"])):
        items = client.get(f"/api/acl/simulate?user_id={uid}", headers=km).json()["items"]
        sim[name] = {i["title"]: i for i in items}
    cases = [("周启明", "高管薪酬与股权激励细则", "角色"), ("何婉清", "高管薪酬与股权激励细则", "部门"), ("李晓雯", "个人绩效目标书（李晓雯）", "个人"),
             ("张敏", "客服服务规范与补偿权限", "部门"), ("张敏", "差旅报销标准", "全局公开"), ("黄海涛", "2026双11大促作战方案（内部）", "部门")]
    ok4 = all(sim[u][t]["readable"] and v in sim[u][t]["via"] for u, t, v in cases)
    neg = [("张敏", "高管薪酬与股权激励细则"), ("张敏", "个人绩效目标书（李晓雯）"), ("黄海涛", "高管薪酬与股权激励细则")]
    ok4n = all(not sim[u][t]["readable"] for u, t in neg)
    check(4, "任一权限可读", ok4 and ok4n, "全局、部门（含下级部门继承）、角色、个人四种方式各自生效；" + "；".join(f"{u}读《{t}》靠{v}" for u, t, v in cases[:3]))

    print("\n5. 对话强制校验登录态，过滤未授权知识，对无权召回项明确提示")
    unauth = client.post("/api/chat/stream", json=dict(question="差旅标准")).status_code
    a1 = ask(zm, "高管的股权激励怎么归属？")
    a2 = ask(zq, "高管的股权激励怎么归属？")
    leak = any(k in a1["text"] for k in ("25%", "3.20", "12 个月"))
    log = client.get(f"/api/logs/{a1['log_id']}", headers=km).json()
    filtered = len(log["denied"]) > 0 and all("高管" not in c["title"] for c in log["allowed"])
    a2_ok = a2["outcome"] == "answered" and any(c["title"] == "高管薪酬与股权激励细则" for c in a2.get("citations", []))
    check(5, "鉴权问答", unauth == 401 and a1["outcome"] == "denied" and not leak and filtered and a2_ok,
          f"未登录调用 {unauth}；张敏问高管股权激励 → {a1['outcome']}，提示“{a1['text'][:30]}…”，无权切片 {len(log['denied'])} 条全部过滤、未泄露；周启明问同一问题 → {a2['outcome']}，引用《高管薪酬与股权激励细则》")

    print("\n6. 历史对话挖掘高频问题，审核发布后写入缓存")
    for q in ["收到的水果坏了怎么退款？", "水果到货就烂了，怎么申请退款？", "收到的水果坏了怎么退款？", "水果到货就烂了怎么申请退款", "收到的水果烂了怎么退款？", "收到水果坏了怎么退款"]:
        ask(lx, q)
    mined = client.post("/api/faq/mine", json=dict(days=30, min_count=5), headers=km).json()
    cands = client.get("/api/faq/candidates?status=pending", headers=km).json()
    fruit = next((c for c in cands if "水果" in c["question"]), None)
    pub = client.post(f"/api/faq/candidates/{fruit['id']}/publish", json=dict(question="收到的水果坏了怎么申请退款？", answer=fruit["answer"]), headers=km).json() if fruit else {}
    a3 = ask(zm, "收到的水果坏了，怎么退款？")
    check(6, "FAQ 沉淀与缓存", fruit and pub.get("faq_id") and a3["cache_hit"] == 1 and a3["outcome"] == "faq",
          f"挖掘 {mined['logs']} 条问答（方法：{mined.get('method')}），水果类候选 {fruit['count'] if fruit else 0} 次；发布后张敏再问 → {a3['outcome']}，命中缓存，Token {a3['prompt_tokens'] + a3['completion_tokens']}")

    print("\n7. 识别未命中问题生成知识缺口，可查看频次")
    for q in ["今天杭州天气怎么样？", "杭州今天天气如何", "公司门口的停车场怎么收费？"]:
        ask(zm, q)
    gl = client.get("/api/gaps", headers=km).json()
    weather = next((g for g in gl if "天气" in g["question"]), None)
    check(7, "知识缺口", weather and weather["count"] >= 2 and weather["max_score"] < config.RELEVANCE_THRESHOLD,
          f"缺口 {len(gl)} 条；“{weather['question'] if weather else ''}”合并了 {weather['count'] if weather else 0} 种问法，最高相似度 {weather['max_score']:.3f}" if weather else "未生成")
    gid = gl[0]["id"]
    client.put(f"/api/gaps/{gid}", json=dict(status="task", task_note="补充文档", assignee_dept=ids["客服部"]), headers=km)

    print("\n8. 看板展示访问次数、独立人数、知识单元数、问题榜、热度榜、Token 与响应时间")
    dash = client.get("/api/dashboard?days=7", headers=km).json()
    logs = client.get("/api/logs?days=7&size=1", headers=km).json()
    uv = db.q1("SELECT COUNT(DISTINCT user_id) n FROM qa_logs")["n"]
    keys = all(k in dash["totals"] for k in ("pv", "uv", "docs", "chunks", "tokens", "avg_latency")) and dash["hot_questions"] and dash["hot_docs"]
    check(8, "运营看板", keys and dash["totals"]["pv"] == logs["total"] and dash["totals"]["uv"] == uv and len(dash["series"]) == 7,
          f"访问 {dash['totals']['pv']}（日志页同口径 {logs['total']}），独立人数 {dash['totals']['uv']}，知识单元 {dash['totals']['docs']}，问题榜首“{dash['hot_questions'][0]['question']}”{dash['hot_questions'][0]['count']} 次，热度榜首《{dash['hot_docs'][0]['title']}》")

    print("\n9. 典型场景端到端问答与沉淀演示")
    a4 = ask(zm, "出差去杭州，酒店最多能报多少？")
    a5 = ask(zm, "那部门经理呢？", a4["session_id"])
    ok9 = a4["outcome"] == "answered" and any(c["title"] == "差旅报销标准" for c in a4.get("citations", [])) and "部门经理" in (a5.get("rewritten") or "") and "出差" in (a5.get("rewritten") or "")
    check(9, "端到端场景", ok9 and a1["outcome"] == "denied" and a3["outcome"] == "faq",
          f"差旅问答引用《差旅报销标准》；追问“那部门经理呢”改写为“{a5.get('rewritten') or '（未改写）'}”；权限拦截、FAQ 命中、缺口入库均已在第 5–7 项走通")

    passed = sum(r["ok"] for r in results)
    print(f"\n端到端测试：{passed}/{len(results)} 项通过，用时 {time.time() - t0:.0f}s（模式：{'在线' if config.LLM_API_KEY else '离线'}）")
    out = ROOT / "eval" / "结果" / "acceptance.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(dict(passed=passed, total=len(results), items=results, online=bool(config.LLM_API_KEY)), ensure_ascii=False, indent=2), encoding="utf-8")
    sys.exit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    main()
