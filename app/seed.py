"""初始化：组织架构、角色与功能权限、演示账号，并导入 语料/ 下的 39 篇文档、按《语料清单》配置数据权限。

用法：python -m app.seed            # 已初始化过则跳过
      python -m app.seed --reset    # 清空运行数据后重建
"""
import shutil
import sys
import time

from . import config, db
from .auth import PERMISSIONS, hash_password

DEPTS = [
    ("青禾优选", None),
    ("总经办", "青禾优选"), ("客服部", "青禾优选"), ("运营部", "青禾优选"), ("商家管理部", "青禾优选"), ("采购部", "青禾优选"),
    ("仓储物流部", "青禾优选"), ("财务部", "青禾优选"), ("人力资源部", "青禾优选"), ("技术部", "青禾优选"),
    ("售后一组", "客服部"), ("售前组", "客服部"),
]
BASIC = ["chat:use", "kb:view"]
ROLES = [
    ("staff", "普通员工", BASIC),
    ("manager", "部门经理", BASIC + ["dash:view"]),
    ("executive", "管理层", BASIC + ["dash:view"]),
    ("kb_admin", "知识管理员", BASIC + ["kb:import", "kb:edit", "kb:delete", "kb:acl", "faq:review", "gap:manage", "dash:view", "log:view"]),
    ("sys_admin", "系统管理员", list(PERMISSIONS)),
]
USERS = [  # 用户名, 姓名, 部门, 岗位, 角色
    ("chenlihang", "陈立航", "总经办", "总经理", ["executive"]),
    ("zhouqiming", "周启明", "总经办", "运营副总经理", ["executive"]),
    ("linhui", "林慧", "财务部", "财务总监", ["executive"]),
    ("hewanqing", "何婉清", "人力资源部", "人力资源部经理", ["manager"]),
    ("huanghaitao", "黄海涛", "运营部", "运营部经理", ["manager"]),
    ("luojia", "罗佳", "客服部", "客服部经理", ["manager"]),
    ("lixiaowen", "李晓雯", "售后一组", "客服组长", ["staff"]),
    ("zhangmin", "张敏", "售后一组", "客服专员", ["staff"]),
    ("wangfang", "王芳", "商家管理部", "商家运营专员", ["staff"]),
    ("zhaolei", "赵磊", "客服部", "知识运营专员", ["kb_admin"]),
    ("zhengkai", "郑凯", "技术部", "技术部经理", ["manager", "sys_admin"]),
]
DEFAULT_PASSWORD = "123456"

# 文件名（不含扩展名） -> 权限；未列出的全局公开
ACL = {
    "客服服务规范与补偿权限": [("department", "客服部")],
    "投诉与纠纷处理流程": [("department", "客服部")],
    "售后工单处理SOP": [("department", "客服部")],
    "账号安全与隐私问题处理指引": [("department", "客服部"), ("department", "技术部")],
    "入驻商家发货与履约规则": [("department", "商家管理部"), ("department", "客服部")],
    "商家违规处理与保证金规则": [("department", "商家管理部")],
    "高管薪酬与股权激励细则": [("department", "人力资源部"), ("role", "executive")],
    "薪酬等级与调薪规则": [("department", "人力资源部"), ("role", "executive")],
    "客服绩效与质检考核办法": [("department", "客服部")],
    "2026双11大促作战方案（内部）": [("department", "运营部"), ("role", "executive")],
    "个人绩效目标书（李晓雯）": [("user", "lixiaowen"), ("user", "luojia")],
}
OWNER = {  # 法规没有归口部门，统一登记为“外部法规”
}


def reset():
    if db._conn is not None:
        db._conn.close()
        db._conn = None
    for p in config.DATA_DIR.glob("kb.sqlite3*"):
        p.unlink()
    shutil.rmtree(config.UPLOAD_DIR, ignore_errors=True)
    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)


def seed_org():
    ids = {}
    for name, parent in DEPTS:
        ids[name] = db.x("INSERT INTO departments (name, parent_id) VALUES (?,?)", (name, ids.get(parent)))
    roles = {}
    for code, name, perms in ROLES:
        roles[code] = db.x("INSERT INTO roles (code, name, permissions) VALUES (?,?,?)", (code, name, db.dumps(perms)))
    users = {}
    for username, name, dept, title, rs in USERS:
        uid = db.x("INSERT INTO users (username, name, password_hash, dept_id, title, created_at) VALUES (?,?,?,?,?,?)",
                   (username, name, hash_password(DEFAULT_PASSWORD), ids[dept], title, db.now()))
        for r in rs:
            db.x("INSERT INTO user_roles (user_id, role_id) VALUES (?,?)", (uid, roles[r]))
        users[username] = uid
    return ids, roles, users


def seed_docs(ids, roles, users, verbose=True):
    from .knowledge import create_document

    files = sorted(p for p in config.CORPUS_DIR.rglob("*")
                   if p.suffix.lower() in (".pdf", ".docx", ".md", ".txt") and p.name != "语料清单.md")
    admin = users["zhaolei"]
    t0 = time.time()
    for p in files:
        rules = ACL.get(p.stem)
        if rules:
            acl = []
            for kind, ref in rules:
                ref_id = {"department": ids, "role": roles, "user": users}[kind][ref]
                acl.append(dict(kind=kind, ref_id=ref_id))
        else:
            acl = [dict(kind="global")]
        rel = p.relative_to(config.CORPUS_DIR)
        doc_id = create_document(p, str(rel), acl=acl, user_id=admin)
        if "公开法规" in rel.parts:
            db.x("UPDATE documents SET owner_dept='外部法规' WHERE id=? AND owner_dept IS NULL", (doc_id,))
        if verbose:
            d = db.q1("SELECT chunk_count, status FROM documents WHERE id=?", (doc_id,))
            print(f"  [{doc_id:02d}] {p.stem}  切片 {d['chunk_count']}  {d['status']}")
    if verbose:
        print(f"导入 {len(files)} 篇，用时 {time.time() - t0:.1f}s")


def main():
    if hasattr(sys.stdout, "reconfigure"):  # Windows 终端或重定向到文件时按 UTF-8 输出中文和符号
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if "--reset" in sys.argv:
        reset()
    if db.q1("SELECT COUNT(*) n FROM users")["n"]:
        print("已初始化，跳过。需要重建请加 --reset")
        return
    ids, roles, users = seed_org()
    print(f"组织：{len(DEPTS)} 个部门，{len(ROLES)} 个角色，{len(USERS)} 个账号（初始密码 {DEFAULT_PASSWORD}）")
    seed_docs(ids, roles, users)


if __name__ == "__main__":
    main()
