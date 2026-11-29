import hashlib
import hmac
import secrets

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from . import db

SESSION_COOKIE = "keyan_session"
SESSION_TTL = 7 * 24 * 3600
PBKDF2_ITER = 120_000


def hash_password(pw: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), PBKDF2_ITER)
    return f"pbkdf2${salt}${dk.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, salt, hexdk = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), PBKDF2_ITER)
        return hmac.compare_digest(dk.hex(), hexdk)
    except Exception:
        return False


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def public(u: dict) -> dict:
    return {k: u[k] for k in ("id", "username", "role", "status", "created_at")}


def current_user(request: Request) -> dict:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        auth = request.headers.get("authorization", "")
        if auth.startswith("Bearer "):
            token = auth[7:]
    if not token:
        raise HTTPException(401, "未登录，请先登录")
    user = db.session_user(token_hash(token))
    if not user:
        raise HTTPException(401, "登录已过期，请重新登录")
    if user["status"] != "active":
        raise HTTPException(403, "账号已被管理员禁用")
    return user


def admin_user(request: Request) -> dict:
    u = current_user(request)
    if u["role"] != "admin":
        raise HTTPException(403, "需要管理员权限")
    return u


def issue_session(response: Response, uid: str) -> None:
    token = secrets.token_urlsafe(32)
    db.create_session(token_hash(token), uid, SESSION_TTL)
    response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_TTL,
                        httponly=True, samesite="lax", path="/")


class Credentials(BaseModel):
    username: str = Field(min_length=3, max_length=24,
                          pattern=r"^[A-Za-z0-9_\-一-鿿]+$")
    password: str = Field(min_length=8, max_length=64)


router = APIRouter()


@router.post("/api/auth/register")
def register(req: Credentials, response: Response):
    if db.get_user_by_name(req.username):
        raise HTTPException(409, "用户名已存在")
    user = db.create_user(req.username, hash_password(req.password))
    issue_session(response, user["id"])
    return public(user)


@router.post("/api/auth/login")
def login(req: Credentials, response: Response):
    u = db.get_user_by_name(req.username)
    if not u or not verify_password(req.password, u["password_hash"]):
        raise HTTPException(401, "用户名或密码错误")
    if u["status"] != "active":
        raise HTTPException(403, "账号已被管理员禁用")
    issue_session(response, u["id"])
    return public(u)


@router.post("/api/auth/logout")
def logout(request: Request, response: Response):
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        db.delete_session(token_hash(token))
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@router.get("/api/auth/me")
def me(request: Request):
    return public(current_user(request))


admin_router = APIRouter()


@admin_router.get("/api/admin/users")
def list_users(request: Request):
    admin_user(request)
    return db.list_users()


class PatchUser(BaseModel):
    status: str | None = Field(default=None, pattern="^(active|disabled)$")
    role: str | None = Field(default=None, pattern="^(admin|user)$")
    password: str | None = Field(default=None, min_length=8, max_length=64)


@admin_router.patch("/api/admin/users/{uid}")
def patch_user(uid: str, req: PatchUser, request: Request):
    me_u = admin_user(request)
    if not db.get_user(uid):
        raise HTTPException(404, "用户不存在")
    if uid == me_u["id"] and (req.status == "disabled" or req.role == "user"):
        raise HTTPException(400, "不能禁用或降权自己")
    db.update_user(uid, status=req.status, role=req.role,
                   password_hash=hash_password(req.password) if req.password else None)
    return public(db.get_user(uid))


@admin_router.delete("/api/admin/users/{uid}")
def remove_user(uid: str, request: Request):
    me_u = admin_user(request)
    if uid == me_u["id"]:
        raise HTTPException(400, "不能删除自己")
    if not db.delete_user(uid):
        raise HTTPException(404, "用户不存在")
    return {"ok": True}