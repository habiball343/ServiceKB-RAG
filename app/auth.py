"""登录、令牌、功能权限（按钮级）与数据权限（四维：全局、部门、角色、个人）。"""
import base64
import hashlib
import hmac
import os
import time

from . import db
from .config import SECRET, TOKEN_HOURS

# 功能权限码：前端据此显示菜单和按钮，后端据此拦截接口
PERMISSIONS = {
    "chat:use": "使用智能问答",
    "kb:view": "查看知识列表",
    "kb:import": "导入文档",
    "kb:edit": "编辑知识与切片",
    "kb:delete": "删除知识",
    "kb:acl": "配置数据权限",
    "faq:review": "审核发布 FAQ",
    "gap:manage": "处理知识缺口",
    "dash:view": "查看运营看板",
    "log:view": "查看问答日志",
    "org:manage": "管理组织、用户与角色",
}


def hash_password(pw, salt=None):
    salt = salt or os.urandom(8).hex()
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 60000).hex()
    return f"{salt}${h}"


def check_password(pw, stored):
    salt, _ = stored.split("$", 1)
    return hmac.compare_digest(hash_password(pw, salt), stored)


def make_token(user_id):
    exp = int(time.time()) + TOKEN_HOURS * 3600
    payload = f"{user_id}.{exp}"
    sig = hmac.new(SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()[:32]
    return base64.urlsafe_b64encode(f"{payload}.{sig}".encode()).decode()


def parse_token(token):
    try:
        raw = base64.urlsafe_b64decode(token.encode()).decode()
        uid, exp, sig = raw.split(".")
        good = hmac.new(SECRET.encode(), f"{uid}.{exp}".encode(), hashlib.sha256).hexdigest()[:32]
        if not hmac.compare_digest(sig, good) or int(exp) < time.time():
            return None
        return int(uid)
    except Exception:
        return None


def dept_ancestors(dept_id):
    """部门及其所有上级部门。给某部门配置的权限，对其下级部门的成员同样生效。"""
    out = set()
    while dept_id and dept_id not in out:
        out.add(dept_id)
        row = db.q1("SELECT parent_id FROM departments WHERE id=?", (dept_id,))
        dept_id = row["parent_id"] if row else None
    return out


def user_context(user_id):
    u = db.q1("SELECT id, username, name, dept_id, title, status FROM users WHERE id=?", (user_id,))
    if not u or u["status"] != "active":
        return None
    roles = db.q("SELECT r.id, r.code, r.name, r.permissions FROM roles r JOIN user_roles ur ON ur.role_id=r.id WHERE ur.user_id=?", (user_id,))
    perms = set()
    for r in roles:
        perms |= set(db.loads(r["permissions"], []))
    dept = db.q1("SELECT name FROM departments WHERE id=?", (u["dept_id"],)) if u["dept_id"] else None
    return dict(u, dept_name=dept["name"] if dept else "", roles=[dict(id=r["id"], code=r["code"], name=r["name"]) for r in roles],
                role_ids={r["id"] for r in roles}, perms=perms, dept_chain=dept_ancestors(u["dept_id"]))


def doc_acl(doc_id):
    return db.q("SELECT kind, ref_id FROM doc_acl WHERE doc_id=?", (doc_id,))


def can_read(acl_rows, ctx):
    """充分条件（OR）：满足任意一条权限实体即可读取。没有任何权限实体的知识单元默认不可读。"""
    for a in acl_rows:
        k, ref = a["kind"], a["ref_id"]
        if k == "global":
            return True
        if k == "department" and ref in ctx["dept_chain"]:
            return True
        if k == "role" and ref in ctx["role_ids"]:
            return True
        if k == "user" and ref == ctx["id"]:
            return True
    return False


def acl_cache():
    """一次取出全部知识单元的权限，问答时避免逐条查询。"""
    out = {}
    for r in db.q("SELECT doc_id, kind, ref_id FROM doc_acl"):
        out.setdefault(r["doc_id"], []).append(r)
    return out


def acl_labels(doc_id):
    """权限标签，用于列表展示。"""
    labels = []
    for a in doc_acl(doc_id):
        if a["kind"] == "global":
            labels.append("全局公开")
        elif a["kind"] == "department":
            r = db.q1("SELECT name FROM departments WHERE id=?", (a["ref_id"],))
            labels.append(f"部门：{r['name'] if r else a['ref_id']}")
        elif a["kind"] == "role":
            r = db.q1("SELECT name FROM roles WHERE id=?", (a["ref_id"],))
            labels.append(f"角色：{r['name'] if r else a['ref_id']}")
        elif a["kind"] == "user":
            r = db.q1("SELECT name FROM users WHERE id=?", (a["ref_id"],))
            labels.append(f"个人：{r['name'] if r else a['ref_id']}")
    return labels or ["未授权"]
