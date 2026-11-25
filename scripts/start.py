"""一键启动：首次运行先初始化（组织架构 + 导入 39 篇语料，约 1 分钟），然后启动服务并打开浏览器。

用法：python scripts/start.py [--port 8002] [--no-browser]
"""
import argparse
import sys
import threading
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8002)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    from app import config, db, seed
    if not db.q1("SELECT COUNT(*) n FROM users")["n"]:
        print("首次运行：初始化组织架构并导入语料……")
        ids, roles, users = seed.seed_org()
        seed.seed_docs(ids, roles, users)
    mode = f"在线（{config.LLM_MODEL}）" if config.LLM_API_KEY else "离线（未配置 LLM_API_KEY，回答为原文摘录）"
    url = f"http://{args.host}:{args.port}"
    print(f"\n模型：{mode}\n地址：{url}\n演示账号：zhangmin / zhouqiming / zhaolei / zhengkai 等，密码均为 123456\n")
    if not args.no_browser:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    import uvicorn
    uvicorn.run("app.main:app", host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
