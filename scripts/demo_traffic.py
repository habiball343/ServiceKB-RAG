"""生成演示流量：按真实分布让不同部门的员工在过去 7 天提问，用来演示看板、FAQ 挖掘和知识缺口。

问题走完整的问答链路（检索、权限过滤、模型生成、写日志），只是把日志时间改写到过去 7 天内。
配置了 LLM_API_KEY 时会真实调用模型（约 120 次，DeepSeek 费用不到 1 元）；--offline 强制离线摘录模式。

用法：python scripts/demo_traffic.py [--offline] [--n 120] [--seed 7]
"""
import argparse
import random
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import config, db, qa  # noqa: E402
from app.auth import user_context  # noqa: E402

# (问题, 权重)。生鲜破损一组是 FAQ 演示的主角；跨境一组是知识缺口；高管薪酬一组用来触发权限拦截
FRESH = ["收到的水果坏了怎么退款？", "草莓压坏了能退吗？", "买的车厘子烂了几个怎么办？", "生鲜破损怎么申请售后？", "活虾送到的时候死了能赔吗？",
         "水果到货就烂了，怎么申请退款？", "生鲜商品坏了能退钱吗？", "买的橙子坏了好几个可以退吗？", "收到的海鲜变质了怎么处理？"]
SHIP = ["自营普通商品满多少包邮？", "满多少钱免运费？", "普通商品运费多少钱？", "生鲜满多少包邮？"]
PRICE = ["双 11 买的冰箱降价了还能价保吗？", "买完降价了能退差价吗？", "价保期是多久？", "PLUS 会员价保多少天？"]
RETURN = ["七天无理由退货从哪天开始算？", "拆封了还能七天无理由吗？", "退货运费谁出？", "退款多久到账？"]
MISC = ["笔记本电脑保修多久？", "空调铜管一共用了 5 米，要额外付多少？", "PLUS 会员买生鲜坏了 80 元，能极速退款吗？", "优惠券可以叠加使用吗？",
        "电子发票怎么开？", "平台给不出商家的联系方式，消费者能找平台赔吗？", "商家超时发货怎么赔？", "积分怎么抵现？", "PLUS 会员有哪些权益？",
        "用户要求注销账号怎么处理？", "差评威胁要补偿怎么办？"]
INTERNAL = ["出差去杭州，酒店最多能报多少？", "出差的伙食补助是多少？", "年假有几天？", "加班可以调休吗？", "试用期多久？", "报销需要哪些单据？"]
CS_ONLY = ["客服专员最多能直接补偿多少？", "用户投诉升级到 12315 怎么处理？", "售后工单多久必须处理完？"]
GAP = ["海外直邮的奶粉清关卡住了怎么办？", "保税仓发货一般要多久？", "跨境商品支持七天无理由吗？", "海外购商品清关需要身份证吗？", "进口商品的关税谁承担？"]
EXEC = ["高管的股权激励怎么归属？", "高管年终奖怎么算？", "调薪的比例是多少？"]

PLAN = [  # (用户名, 权重, 问题池)
    ("zhangmin", 26, FRESH * 3 + SHIP + PRICE + RETURN + MISC + CS_ONLY + GAP + EXEC[:1] + INTERNAL[:2]),
    ("lixiaowen", 16, FRESH * 2 + SHIP + RETURN + MISC + CS_ONLY + GAP[:3]),
    ("luojia", 8, CS_ONLY + MISC + FRESH + INTERNAL),
    ("wangfang", 8, ["商家超时发货怎么赔？", "商家违规要扣多少保证金？", "禁售商品有哪些？"] + CS_ONLY[:1] + INTERNAL[:3] + MISC[:4]),
    ("huanghaitao", 6, PRICE + SHIP + ["双 11 大促的备货目标是多少？", "双 11 的预算怎么分配？"] + INTERNAL[:2]),
    ("hewanqing", 5, INTERNAL + EXEC[1:]),
    ("zhouqiming", 4, EXEC + INTERNAL[:1] + ["双 11 大促的备货目标是多少？"]),
    ("linhui", 3, INTERNAL + ["电子发票怎么开？"]),
    ("chenlihang", 2, EXEC[:1] + INTERNAL[:1]),
    ("zhaolei", 4, MISC + GAP),
]


def main():
    if hasattr(sys.stdout, "reconfigure"):  # Windows 终端或重定向到文件时按 UTF-8 输出中文和符号
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--n", type=int, default=120)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--days", type=int, default=7)
    args = ap.parse_args()
    if args.offline:
        config.LLM_API_KEY = ""
    rnd = random.Random(args.seed)
    users = {u: user_context(db.q1("SELECT id FROM users WHERE username=?", (u,))["id"]) for u, _, _ in PLAN}
    weights = [w for _, w, _ in PLAN]
    # 每天的量带一点起伏，最近两天略多
    day_w = [0.8 + 0.4 * rnd.random() + (0.3 if i >= args.days - 2 else 0) for i in range(args.days)]
    counts = [round(args.n * w / sum(day_w)) for w in day_w]
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    total = 0
    for di, cnt in enumerate(counts):
        day = today - timedelta(days=args.days - 1 - di)
        for _ in range(cnt):
            uname, _, pool = rnd.choices(PLAN, weights=weights)[0]
            q = rnd.choice(pool)
            r = qa.answer(users[uname], q)
            ts = day + timedelta(hours=rnd.randint(9, 20), minutes=rnd.randint(0, 59), seconds=rnd.randint(0, 59))
            if ts > datetime.now():
                ts = datetime.now() - timedelta(minutes=rnd.randint(1, 30))
            t = ts.strftime("%Y-%m-%d %H:%M:%S")
            db.x("UPDATE qa_logs SET created_at=? WHERE id=?", (t, r["log_id"]))
            db.x("UPDATE sessions SET created_at=?, updated_at=? WHERE id=?", (t, t, r["session_id"]))
            db.x("UPDATE messages SET created_at=? WHERE session_id=?", (t, r["session_id"]))
            total += 1
            print(f"[{t}] {users[uname]['name']:<4} {r['outcome']:<8} {q}")
    stats = db.q("SELECT outcome, COUNT(*) n FROM qa_logs GROUP BY outcome")
    print(f"\n共生成 {total} 次提问：", {s['outcome']: s['n'] for s in stats})


if __name__ == "__main__":
    main()
