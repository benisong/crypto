"""
纯字符串 2FA 初始化与登录鉴权
"""
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Optional

import pyotp
from fastapi import Cookie, HTTPException, Request
from pydantic import BaseModel

from storage import get_config_value, set_config_value


# 登录限流：每个 IP 每分钟最多 5 次尝试
login_attempts = defaultdict(list)
MAX_ATTEMPTS_PER_MINUTE = 5

# Session 存储（内存中，重启后失效）
sessions = {}
SESSION_DURATION = timedelta(days=30)


class SetupRequest(BaseModel):
    code: str


class LoginRequest(BaseModel):
    code: str


def generate_totp_secret() -> str:
    """生成随机 Base32 密钥"""
    return pyotp.random_base32()


def verify_totp_code(secret: str, code: str) -> bool:
    """验证 6 位动态码"""
    totp = pyotp.TOTP(secret)
    return totp.verify(code, valid_window=1)


def check_rate_limit(ip: str) -> bool:
    """检查登录限流"""
    now = time.time()
    # 清理 60 秒前的记录
    login_attempts[ip] = [t for t in login_attempts[ip] if now - t < 60]

    if len(login_attempts[ip]) >= MAX_ATTEMPTS_PER_MINUTE:
        return False

    login_attempts[ip].append(now)
    return True


def create_session() -> str:
    """创建新会话"""
    session_id = pyotp.random_base32()
    now = datetime.now(timezone.utc)
    sessions[session_id] = {
        "created_at": now,
        "expires_at": now + SESSION_DURATION
    }
    return session_id


def verify_session(session_id: Optional[str]) -> bool:
    """验证会话是否有效"""
    if not session_id or session_id not in sessions:
        return False

    session = sessions[session_id]
    if datetime.now(timezone.utc) > session["expires_at"]:
        del sessions[session_id]
        return False

    return True


def delete_session(session_id: Optional[str]):
    """删除会话"""
    if session_id and session_id in sessions:
        del sessions[session_id]


def require_auth(request: Request, session_id: Optional[str] = Cookie(None, alias="session_id")):
    """验证登录状态的依赖注入"""
    if not verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录或会话已过期")


def is_totp_initialized() -> bool:
    """检查是否已初始化 2FA"""
    totp_secret = get_config_value("totp_secret")
    return bool(totp_secret)
