"""Auth routes 鈥?register, login, JWT token issuance."""
import bcrypt
import re
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update
from app.database import get_db
from app.models.user import User
from app.models.session import Session
from app.models.project import Project
from app.models.file import File
from app.models.library_file import LibraryFile
from app.models.task import Task
from app.models.protocol_run import ProtocolRun
from app.models.memory import Memory
from app.config import settings
from app.services.site_usage import is_admin, record
from jose import jwt
from pydantic import BaseModel, EmailStr
from datetime import datetime, timedelta


router = APIRouter(prefix="/api/auth", tags=["auth"])


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(password: str, hash_str: str) -> bool:
    return bcrypt.checkpw(password.encode(), hash_str.encode())


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str
    display_name: str
    is_guest: bool = False


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user_id: str
    display_name: str


def create_token(user: User) -> str:
    expire = datetime.utcnow() + timedelta(minutes=settings.jwt_expire_minutes)
    payload = {"sub": user.id, "email": user.email, "exp": expire}
    return jwt.encode(payload, settings.secret_key, algorithm=settings.jwt_algorithm)


@router.post("/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
async def register(req: RegisterRequest, db: AsyncSession = Depends(get_db)):
    # Check if email already exists
    result = await db.execute(select(User).where(User.email == req.email))
    if result.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Email already registered")
    if len(req.password) < 8 or not re.search(r"[0-9]", req.password) or not re.search(r"[A-Za-z]", req.password):
        raise HTTPException(status_code=422, detail="密码至少8位，且包含数字和字母")

    user = User(
        email=req.email,
        password_hash=hash_password(req.password),
        display_name=req.display_name,
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)

    token = create_token(user)
    response = TokenResponse(access_token=token, user_id=user.id, display_name=user.display_name)
    await record(db, "register", user.id)
    return response


@router.post("/login", response_model=TokenResponse)
async def login(req: LoginRequest, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(User).where(User.email == req.email))
    user = result.scalar_one_or_none()
    if not user or not verify_password(req.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password")

    token = create_token(user)
    response = TokenResponse(access_token=token, user_id=user.id, display_name=user.display_name)
    await record(db, "login", user.id)
    return response


class GuestRequest(BaseModel):
    pass  # no fields needed


class ProfileUpdate(BaseModel):
    display_name: str


class ProfileOut(BaseModel):
    user_id: str
    email: str
    display_name: str
    is_guest: bool = False
    can_view_usage: bool = False


@router.get("/me", response_model=ProfileOut)
async def get_me(request: Request, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(User).where(User.id == request.state.user_id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return ProfileOut(
        user_id=user.id,
        email=user.email,
        display_name=user.display_name,
        can_view_usage=is_admin(user),
        is_guest=user.email.endswith("@anonymous.local"),
    )


@router.patch("/me", response_model=ProfileOut)
async def update_me(req: ProfileUpdate, request: Request, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(User).where(User.id == request.state.user_id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    name = req.display_name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="显示名称不能为空")
    user.display_name = name[:80]
    await db.commit()
    await db.refresh(user)
    return ProfileOut(
        user_id=user.id,
        email=user.email,
        display_name=user.display_name,
        can_view_usage=is_admin(user),
        is_guest=user.email.endswith("@anonymous.local"),
    )


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


@router.post("/me/password")
async def change_password(req: ChangePasswordRequest, request: Request, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(User).where(User.id == request.state.user_id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if not verify_password(req.current_password, user.password_hash):
        raise HTTPException(status_code=400, detail="当前密码不正确")
    if len(req.new_password) < 8 or not re.search(r"[0-9]", req.new_password) or not re.search(r"[A-Za-z]", req.new_password):
        raise HTTPException(status_code=422, detail="新密码至少8位，且包含数字和字母")
    user.password_hash = hash_password(req.new_password)
    await db.commit()
    return {"ok": True}


@router.post("/guest", response_model=TokenResponse)
async def guest(db: AsyncSession = Depends(get_db)):
    """Create a temporary guest user and return a token."""
    import uuid
    guest_id = uuid.uuid4().hex
    user = User(
        email=f"guest-{guest_id}@anonymous.local",
        password_hash=hash_password(uuid.uuid4().hex),
        display_name=f"Guest-{guest_id[:8]}",
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    token = create_token(user)
    return TokenResponse(access_token=token, user_id=user.id, display_name=user.display_name, is_guest=True)


class ClaimRequest(BaseModel):
    guest_token: str


@router.post("/claim")
async def claim_guest_data(req: ClaimRequest, request: Request, db: AsyncSession = Depends(get_db)):
    """Migrate data owned by the previous guest account into the signed-in user account."""
    try:
        payload = jwt.decode(req.guest_token, settings.secret_key, algorithms=[settings.jwt_algorithm])
    except Exception:
        raise HTTPException(status_code=401, detail="游客凭据无效")
    guest_id = payload.get("sub")
    if not guest_id or guest_id == request.state.user_id:
        return {"migrated": 0}
    guest_user = await db.get(User, guest_id)
    if not guest_user or not guest_user.email.endswith("@anonymous.local"):
        raise HTTPException(status_code=400, detail="仅支持迁移游客数据")

    target = await db.get(User, request.state.user_id)
    if not target or target.email.endswith("@anonymous.local"):
        raise HTTPException(status_code=403, detail="请先登录正式账号")
    migrated = 0
    for model in (Session, Project, File, LibraryFile, Task, ProtocolRun, Memory):
        result = await db.execute(
            update(model).where(model.user_id == guest_id).values(user_id=request.state.user_id)
        )
        rowcount = getattr(result, "rowcount", 0) or 0
        if rowcount > 0:
            migrated += rowcount
    await db.commit()
    return {"migrated": migrated}
