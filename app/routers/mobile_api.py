# ═══════════════════════════════════════════════════════════════════
#  routers/mobile_api.py — النسخة الكاملة المحدّثة (الإصدار 2)
#  الإصلاحات الجديدة:
#   1) connect: try/except + rollback + معالجة IntegrityError (race)
#   2) _build_subscription_response: _to_iso آمن (لا AttributeError)
#   3) log_event: لا يُسقط الطلب عند الفشل
#   4) alias لـ /api/clients/sync (توافق مع التطبيق القديم)
#   5) logger + traceback لتشخيص 500
# ═══════════════════════════════════════════════════════════════════

import os
import hmac
import uuid as _uuid
import hashlib
import json
import secrets
import logging
import traceback
from typing import Optional
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from ..database import get_db
from .. import crud, crud_contacts, schemas


logger = logging.getLogger("uvicorn.error")

router = APIRouter(prefix="/api", tags=["Mobile App"])


# ═══════════════════════════════════════════════════════════════════
#  التحقق من مفتاح API
# ═══════════════════════════════════════════════════════════════════

MOBILE_API_KEY = os.getenv("MOBILE_API_KEY", "").strip()


def verify_mobile_key(x_api_key: Optional[str] = Header(None)):
    if not MOBILE_API_KEY:
        return
    if not x_api_key or x_api_key != MOBILE_API_KEY:
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key")


# ═══════════════════════════════════════════════════════════════════
#  Pydantic Models
# ═══════════════════════════════════════════════════════════════════

class ConnectRequest(BaseModel):
    user_id: str
    device_id: str = ""
    android_id: str
    install_uuid: str
    public_ip: str
    local_ip: str
    location_info: str
    device_model: str
    os_version: str
    network_type: str
    saved_contacts_count: int = 0
    free_contacts_used: int = 0
    free_contacts_limit: int = 100
    free_tier_exhausted: bool = False
    plan_type: str = "FREE"
    active_code: Optional[str] = None
    app_version: str = "1.0"

    # ═══ الحقول الزمنية ═══
    elapsed_minutes: Optional[int] = None
    elapsed_seconds: Optional[int] = None
    remaining_minutes: Optional[int] = None
    remaining_seconds: Optional[int] = None
    subscription_started_at: Optional[int] = None
    subscription_expires_at: Optional[int] = None

    # ═══ الحساب والربط ═══
    account_id: Optional[str] = None
    account_type: Optional[str] = None
    account_status: Optional[str] = None
    recovery_secret_hash: Optional[str] = None
    restore_count: Optional[int] = None
    email: Optional[str] = None
    bound_email: Optional[str] = None
    phone: Optional[str] = Field(default=None, max_length=40)
    bound_phone: Optional[str] = Field(default=None, max_length=40)


class ActivateRequest(BaseModel):
    code: str
    user_id: str
    device_id: str = ""
    android_id: str
    install_uuid: str
    public_ip: str
    local_ip: str
    location_info: str
    device_model: str
    os_version: str
    network_type: str
    saved_contacts_count: int = 0
    app_version: str = "1.0"
    account_id: Optional[str] = None
    account_type: Optional[str] = None
    recovery_secret: Optional[str] = None

    # ═══ الحقول الزمنية ═══
    elapsed_minutes: Optional[int] = None
    elapsed_seconds: Optional[int] = None
    remaining_minutes: Optional[int] = None
    remaining_seconds: Optional[int] = None
    subscription_started_at: Optional[int] = None
    subscription_expires_at: Optional[int] = None

    # ═══ الحساب والربط ═══
    account_status: Optional[str] = None
    recovery_secret_hash: Optional[str] = None
    email: Optional[str] = None
    bound_email: Optional[str] = None
    phone: Optional[str] = Field(default=None, max_length=40)
    bound_phone: Optional[str] = Field(default=None, max_length=40)


class VerifyRequest(BaseModel):
    code: str
    user_id: str
    device_id: str = ""
    android_id: str
    public_ip: str
    local_ip: str
    device_model: str
    saved_contacts_count: int = 0
    used_quota_count: int = 0

    # ═══ الحقول الزمنية ═══
    elapsed_minutes: Optional[int] = None
    elapsed_seconds: Optional[int] = None
    remaining_minutes: Optional[int] = None
    remaining_seconds: Optional[int] = None
    subscription_started_at: Optional[int] = None
    subscription_expires_at: Optional[int] = None

    # ═══ الحساب ═══
    account_id: Optional[str] = None
    account_type: Optional[str] = None
    account_status: Optional[str] = None
    recovery_secret_hash: Optional[str] = None
    email: Optional[str] = None
    bound_email: Optional[str] = None
    phone: Optional[str] = Field(default=None, max_length=40)
    bound_phone: Optional[str] = Field(default=None, max_length=40)


class UsageRequest(BaseModel):
    code: str
    user_id: str
    device_id: str = ""
    public_ip: str
    used_contacts: int
    total_contacts: int
    plan_type: str = "SUBSCRIBED"

    # ═══ الحقول الزمنية ═══
    elapsed_minutes: Optional[int] = None
    elapsed_seconds: Optional[int] = None
    remaining_minutes: Optional[int] = None
    remaining_seconds: Optional[int] = None
    subscription_started_at: Optional[int] = None
    subscription_expires_at: Optional[int] = None

    account_id: Optional[str] = None
    account_type: Optional[str] = None
    recovery_secret_hash: Optional[str] = None
    email: Optional[str] = None
    bound_email: Optional[str] = None
    phone: Optional[str] = Field(default=None, max_length=40)
    bound_phone: Optional[str] = Field(default=None, max_length=40)


class ReviewRequest(BaseModel):
    user_id: str
    device_id: str = ""
    requested_code: str = ""
    public_ip: str
    local_ip: str
    device_model: str
    location_info: str
    saved_contacts_count: int = 0
    notes: str = ""
    account_id: Optional[str] = None
    account_type: Optional[str] = None
    recovery_secret_hash: Optional[str] = None
    email: Optional[str] = None
    bound_email: Optional[str] = None
    phone: Optional[str] = Field(default=None, max_length=40)
    bound_phone: Optional[str] = Field(default=None, max_length=40)


class UsageLogRequest(BaseModel):
    user_id: str
    device_id: str = ""
    ip: Optional[str] = None


class RestoreRequestMobile(BaseModel):
    recovery_secret: Optional[str] = Field(default=None, min_length=6, max_length=64)
    recovery_code: Optional[str] = Field(default=None, min_length=8, max_length=64)
    current_user_id: str
    android_id: Optional[str] = None
    install_uuid: Optional[str] = None
    device_model: Optional[str] = None
    os_version: Optional[str] = None
    network_type: Optional[str] = None
    local_ip: Optional[str] = None
    public_ip: Optional[str] = None


class RecoveryCodeRequestBody(BaseModel):
    user_id: str
    code: str
    reason: Optional[str] = Field(default=None, max_length=500)


class RecoverIdentityRequest(BaseModel):
    """طلب استعادة الهوية عبر رقم الجوال (مع دعم البريد للتوافق)."""
    email: Optional[str] = None
    phone: Optional[str] = Field(default=None, max_length=40)
    bound_phone: Optional[str] = Field(default=None, max_length=40)
    current_user_id: str
    android_id: Optional[str] = None
    install_uuid: Optional[str] = None
    device_model: Optional[str] = None
    os_version: Optional[str] = None
    public_ip: Optional[str] = None
    local_ip: Optional[str] = None
    network_type: Optional[str] = None


class RecoverIdentityResponse(BaseModel):
    """استجابة البحث عن الهوية القديمة."""
    found: bool
    message: str
    old_user_id: Optional[str] = None
    account_id: Optional[str] = None
    account_type: Optional[str] = None
    account_status: Optional[str] = None
    plan_label: Optional[str] = None
    subscription_expires_at: Optional[int] = None
    remaining_minutes: Optional[int] = None
    device_model: Optional[str] = None
    user_fullname: Optional[str] = None
    bound_email: Optional[str] = None
    bound_phone: Optional[str] = None
    restore_count: Optional[int] = None
    confirm_token: Optional[str] = None
    confirm_expires_at: Optional[int] = None
    recovery_secret_hash: Optional[str] = None
    has_recovery_code: Optional[bool] = None
    recovery_configured: Optional[bool] = None


class ConfirmRecoverIdentityRequest(BaseModel):
    """تأكيد الاستعادة بعد التحقق من كود الاستعادة."""
    confirm_token: str
    current_user_id: str
    recovery_secret_hash: Optional[str] = None
    recovery_secret: Optional[str] = None
    android_id: Optional[str] = None
    install_uuid: Optional[str] = None
    device_model: Optional[str] = None
    os_version: Optional[str] = None
    public_ip: Optional[str] = None
    local_ip: Optional[str] = None
    network_type: Optional[str] = None


class ConfirmRecoverIdentityResponse(BaseModel):
    """نتيجة تأكيد الاستعادة."""
    success: bool
    message: str
    old_user_id: Optional[str] = None
    current_user_id: Optional[str] = None
    account_id: Optional[str] = None
    account_status: Optional[str] = None
    subscription_expires_at: Optional[int] = None
    remaining_minutes: Optional[int] = None
    plan_label: Optional[str] = None
    synced: bool = False
    recovery_verified: Optional[bool] = None
    recovery_secret_hash: Optional[str] = None


# ═══════════════════════════════════════════════════════════════════
#  دوال مساعدة
# ═══════════════════════════════════════════════════════════════════

def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _now_ms() -> int:
    return int(_now_utc().timestamp() * 1000)


def _to_iso(v) -> Optional[str]:
    """تحويل آمن لأي قيمة إلى ISO string — يمنع AttributeError على string."""
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.isoformat()
    return str(v)


def _hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.strip().encode("utf-8")).hexdigest()


def _clean_email(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    val = str(raw).strip().lower()
    return val if ("@" in val and "." in val) else None


def _clean_phone(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    val = str(raw).strip()
    digits = "".join(ch for ch in val if ch.isdigit())
    return val if len(digits) >= 7 else None


def _phone_digits(raw: Optional[str]) -> str:
    if not raw:
        return ""
    return "".join(ch for ch in str(raw) if ch.isdigit())


def _clean_account_id(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    val = str(raw).strip()
    if not val or val.lower() == "pending" or val.upper().startswith("USR-"):
        return None
    return val


def _clean_recovery_hash(
    req_hash: Optional[str],
    raw_secret: Optional[str] = None,
) -> Optional[str]:
    if req_hash and str(req_hash).strip():
        return str(req_hash).strip().lower()
    if raw_secret and str(raw_secret).strip():
        return _hash_secret(str(raw_secret))
    return None


def _looks_like_phone(raw: Optional[str]) -> bool:
    if not raw:
        return False
    val = str(raw).strip()
    if "@" in val or val.lower() == "pending" or val.upper().startswith("USR-"):
        return False
    return len(_phone_digits(val)) >= 7


def _find_row_by_identity(db: Session, req: ConnectRequest) -> Optional[str]:
    clean_email = _clean_email(req.bound_email) or _clean_email(req.email) or ""
    clean_phone = _clean_phone(req.bound_phone) or _clean_phone(req.phone) or ""
    phone_digits = _phone_digits(clean_phone)
    clean_acct = _clean_account_id(req.account_id) or ""

    row = db.execute(text("""
        SELECT code FROM subscription_codes
        WHERE install_uuid = :uuid
           OR (current_user_id = :uid AND current_user_id IS NOT NULL AND current_user_id != '')
           OR (bound_user_id = :uid AND bound_user_id IS NOT NULL AND bound_user_id != '')
           OR (:email != '' AND LOWER(COALESCE(bound_email, '')) = :email)
           OR (:phone_digits != '' AND REPLACE(REPLACE(REPLACE(COALESCE(bound_phone, ''), '+', ''), ' ', ''), '-', '') = :phone_digits)
           OR (:phone_digits != '' AND REPLACE(REPLACE(REPLACE(COALESCE(account_id, ''), '+', ''), ' ', ''), '-', '') = :phone_digits)
           OR (:acct != '' AND LOWER(COALESCE(account_id, '')) = LOWER(:acct))
           OR (account_id = :uid AND account_id IS NOT NULL AND account_id != '')
           OR (code = :active_code AND :active_code != '')
        ORDER BY
            CASE WHEN install_uuid = :uuid THEN 0
                 WHEN current_user_id = :uid THEN 1
                 WHEN bound_user_id = :uid THEN 2
                 WHEN :email != '' AND LOWER(COALESCE(bound_email, '')) = :email THEN 3
                 WHEN :phone_digits != '' AND REPLACE(REPLACE(REPLACE(COALESCE(bound_phone, ''), '+', ''), ' ', ''), '-', '') = :phone_digits THEN 4
                 WHEN :acct != '' AND LOWER(COALESCE(account_id, '')) = LOWER(:acct) THEN 5
                 WHEN account_id = :uid THEN 6
                 ELSE 7 END
        LIMIT 1
    """), {
        "uuid": req.install_uuid,
        "uid": req.user_id,
        "email": clean_email,
        "phone_digits": phone_digits,
        "acct": clean_acct,
        "active_code": (req.active_code or "").strip().upper(),
    }).fetchone()
    return row[0] if row else None


# ═══════════════════════════════════════════════════════════════════
#  ⭐ الدالة الموحدة لبناء استجابة كاملة (محدّثة: _to_iso آمن)
# ═══════════════════════════════════════════════════════════════════

def _build_subscription_response(
    db: Session,
    code: str,
    status_override: Optional[str] = None,
    message_override: Optional[str] = None,
) -> dict:
    row = db.execute(text("""
        SELECT
            code, plan_label, is_subscribed, is_active, is_trial, is_lifetime,
            duration_minutes, max_contacts, used_contacts,
            account_id, account_type, user_fullname,
            bound_user_id, current_user_id, bound_ip,
            account_status, suspended_at, restore_requested_at,
            last_restored_at, restore_count,
            subscription_started_at, subscription_expires_at,
            remaining_minutes, activated_at, expires_at,
            device_id, android_id, install_uuid,
            public_ip, local_ip, location_info, device_model,
            os_version, network_type,
            saved_contacts_count, free_contacts_used, free_contacts_limit,
            free_tier_exhausted, app_version,
            bound_email, bound_email_verified_at,
            bound_phone, bound_phone_verified_at,
            binding_method, binding_updated_at, binding_updated_by,
            recovery_secret_hash,
            first_seen, last_seen, created_at
        FROM subscription_codes
        WHERE code = :code
    """), {"code": code.strip().upper()}).fetchone()

    if not row:
        return {
            "valid": False,
            "is_subscribed": False,
            "is_active": False,
            "is_trial": False,
            "is_lifetime": False,
            "status": "not_found",
            "message": "الكود غير موجود",
            "code": code.strip().upper(),
        }

    m = dict(row._mapping)
    now_ms = _now_ms()
    effective_expires = m.get("subscription_expires_at") or m.get("expires_at")
    started = (
        m.get("subscription_started_at")
        or m.get("activated_at")
        or m.get("created_at")
    )
    if isinstance(started, datetime):
        started = int(started.timestamp() * 1000)
    is_lifetime = bool(m.get("is_lifetime"))

    remaining_secs = None
    remaining_mins = m.get("remaining_minutes")
    if is_lifetime:
        remaining_secs = None
        remaining_mins = None
    elif effective_expires:
        remaining_secs = max(0, (int(effective_expires) - now_ms) // 1000)
        remaining_mins = remaining_secs // 60

    elapsed_secs = None
    elapsed_mins = None
    if started:
        elapsed_secs = max(0, (now_ms - int(started)) // 1000)
        elapsed_mins = elapsed_secs // 60

    account_status = m.get("account_status") or "active"
    is_expired = bool(
        not is_lifetime
        and effective_expires
        and int(effective_expires) < now_ms
    )
    is_suspended = account_status == "suspended"

    final_active = bool(
        m.get("is_active")
        and m.get("is_subscribed")
        and not is_suspended
        and not is_expired
    )

    if status_override:
        status_value = status_override
    elif is_suspended:
        status_value = "suspended"
    elif is_expired:
        status_value = "expired"
    elif final_active:
        status_value = "active"
    else:
        status_value = "inactive"

    if message_override:
        message_value = message_override
    elif is_suspended:
        message_value = "الحساب موقوف — يرجى التواصل مع الدعم"
    elif is_expired:
        message_value = "الاشتراك منتهي"
    elif final_active:
        message_value = "الاشتراك فعّال"
    else:
        message_value = "الاشتراك غير فعّال"

    effective_phone = m.get("bound_phone") or (
        m.get("account_id") if _looks_like_phone(m.get("account_id")) else None
    )
    recovery_hash = m.get("recovery_secret_hash")

    return {
        "valid": final_active,
        "is_subscribed": bool(m.get("is_subscribed")),
        "is_active": bool(m.get("is_active")),
        "is_trial": bool(m.get("is_trial")),
        "is_lifetime": is_lifetime,
        "status": status_value,
        "message": message_value,
        "code": m.get("code", ""),
        "plan_label": m.get("plan_label", ""),
        "plan_type": m.get("account_type") or "FREE",
        "duration_minutes": m.get("duration_minutes") or 0,
        "max_contacts": m.get("max_contacts"),
        "used_contacts": m.get("used_contacts") or 0,
        "deleted_contacts_count": 0,
        "free_contacts_used": m.get("free_contacts_used") or 0,
        "free_contacts_limit": m.get("free_contacts_limit") or 100,
        "free_tier_exhausted": bool(m.get("free_tier_exhausted")),
        "activated_at": m.get("activated_at"),
        "subscription_started_at": started,
        "expires_at": effective_expires,
        "subscription_expires_at": effective_expires,
        "remaining_minutes": remaining_mins,
        "remaining_seconds": remaining_secs,
        "elapsed_minutes": elapsed_mins,
        "elapsed_seconds": elapsed_secs,
        "account_id": m.get("account_id"),
        "account_type": m.get("account_type"),
        "account_status": account_status,
        "email": m.get("bound_email"),
        "phone": effective_phone,
        "bound_email": m.get("bound_email"),
        "bound_phone": effective_phone,
        "bound_email_verified_at": m.get("bound_email_verified_at"),
        "bound_phone_verified_at": m.get("bound_phone_verified_at"),
        "binding_method": m.get("binding_method"),
        "binding_updated_at": m.get("binding_updated_at"),
        "binding_updated_by": m.get("binding_updated_by"),
        "recovery_secret_hash": recovery_hash,
        "has_recovery_code": bool(recovery_hash),
        "bound_user_id": m.get("bound_user_id"),
        "current_user_id": m.get("current_user_id"),
        "bound_ip": m.get("bound_ip"),
        "device_id": m.get("device_id"),
        "android_id": m.get("android_id"),
        "install_uuid": m.get("install_uuid"),
        "public_ip": m.get("public_ip"),
        "local_ip": m.get("local_ip"),
        "location_info": m.get("location_info"),
        "device_model": m.get("device_model"),
        "os_version": m.get("os_version"),
        "network_type": m.get("network_type"),
        "restore_count": m.get("restore_count") or 0,
        "suspended_at": m.get("suspended_at"),
        "restore_requested_at": m.get("restore_requested_at"),
        "last_restored_at": m.get("last_restored_at"),
        "enforce_ip_lock": False,
        "prevent_duplicate_per_device": True,
        "app_version": m.get("app_version"),
        # ✅ آمن: _to_iso بدل .isoformat() المباشر
        "first_seen": _to_iso(m.get("first_seen")),
        "last_seen": _to_iso(m.get("last_seen")),
    }


# ═══════════════════════════════════════════════════════════════════
#  ⭐ Endpoints — الاشتراك (connect محدّث بالكامل)
# ═══════════════════════════════════════════════════════════════════

@router.post("/subscription/connect", dependencies=[Depends(verify_mobile_key)])
def connect(req: ConnectRequest, db: Session = Depends(get_db)):
    """
    الاتصال بالاشتراك:
      - يبحث عن صف قائم بالهوية (install_uuid / user_id / email / phone / account_id).
      - إن وُجد: تحديث شامل.
      - إن لم يوجد: إنشاء صف DEV-...
      - يعالج IntegrityError (race condition على الفهارس الفريدة) بإعادة البحث.
      - log_event لا يُسقط الطلب عند الفشل.
    """
    try:
        return _connect_impl(req, db)
    except IntegrityError as e:
        db.rollback()
        logger.warning("connect IntegrityError: %s", e)
        # race condition: صف أُنشئ للتوّ — أعد البحث
        try:
            code = _find_row_by_identity(db, req)
        except Exception:
            code = None
        if code:
            return _build_subscription_response(
                db, code,
                status_override="connected",
                message_override="تم الاتصال بنجاح",
            )
        raise HTTPException(
            status_code=409,
            detail="تعارض في البيانات: account_id أو bound_phone/email مرتبط بكود آخر",
        )
    except HTTPException:
        raise
    except SQLAlchemyError as e:
        db.rollback()
        logger.error("connect SQLAlchemyError: %s\n%s", e, traceback.format_exc())
        raise HTTPException(status_code=500, detail="خطأ في قاعدة البيانات")
    except Exception as e:
        db.rollback()
        logger.error("connect UNHANDLED: %s\n%s", e, traceback.format_exc())
        raise HTTPException(status_code=500, detail="خطأ غير متوقع في الخادم")


def _connect_impl(req: ConnectRequest, db: Session) -> dict:
    """التنفيذ الفعلي لـ connect (مفصول لسهولة try/except)."""
    code = _find_row_by_identity(db, req)
    now_ms = _now_ms()

    bound_email = _clean_email(req.bound_email) or _clean_email(req.email)
    bound_phone = _clean_phone(req.bound_phone) or _clean_phone(req.phone)
    req_account_id = _clean_account_id(req.account_id)
    if not bound_phone and _looks_like_phone(req_account_id):
        bound_phone = req_account_id
    req_account_type = (
        req.account_type.strip().lower()
        if req.account_type and req.account_type.strip().lower() not in ("", "pending")
        else None
    )
    recovery_hash = _clean_recovery_hash(req.recovery_secret_hash)

    # ═══ إذا وُجد الصف: تحديث شامل ═══
    if code:
        db.execute(text("""
            UPDATE subscription_codes SET
                current_user_id = COALESCE(NULLIF(current_user_id, ''), :user_id),
                bound_user_id = COALESCE(NULLIF(bound_user_id, ''), :user_id),
                device_id = :device_id,
                android_id = :android_id,
                install_uuid = :install_uuid,
                public_ip = :public_ip,
                local_ip = :local_ip,
                location_info = :location_info,
                device_model = :device_model,
                os_version = :os_version,
                network_type = :network_type,
                saved_contacts_count = :saved_contacts_count,
                free_contacts_used = :free_contacts_used,
                free_contacts_limit = :free_contacts_limit,
                free_tier_exhausted = :free_tier_exhausted,
                app_version = :app_version,
                bound_email = CASE
                    WHEN :bound_email IS NOT NULL THEN :bound_email
                    ELSE bound_email
                END,
                bound_phone = CASE
                    WHEN :bound_phone IS NOT NULL THEN :bound_phone
                    ELSE bound_phone
                END,
                bound_email_verified_at = CASE
                    WHEN :bound_email IS NOT NULL AND (bound_email IS NULL OR bound_email = '' OR bound_email <> :bound_email)
                    THEN :now_ms
                    ELSE bound_email_verified_at
                END,
                bound_phone_verified_at = CASE
                    WHEN :bound_phone IS NOT NULL AND (bound_phone IS NULL OR bound_phone = '' OR bound_phone <> :bound_phone)
                    THEN :now_ms
                    ELSE bound_phone_verified_at
                END,
                binding_method = CASE
                    WHEN :bound_email IS NOT NULL OR :bound_phone IS NOT NULL
                    THEN COALESCE(NULLIF(binding_method, ''), 'app_connect')
                    ELSE binding_method
                END,
                binding_updated_at = CASE
                    WHEN :bound_email IS NOT NULL OR :bound_phone IS NOT NULL
                    THEN :now_ms
                    ELSE binding_updated_at
                END,
                binding_updated_by = CASE
                    WHEN :bound_email IS NOT NULL OR :bound_phone IS NOT NULL
                    THEN :user_id
                    ELSE binding_updated_by
                END,
                account_type = CASE
                    WHEN :bound_phone IS NOT NULL AND (account_type IS NULL OR account_type IN ('', 'pending'))
                    THEN 'phone'
                    WHEN :bound_email IS NOT NULL AND (account_type IS NULL OR account_type IN ('', 'pending'))
                    THEN 'email'
                    WHEN :req_account_type IS NOT NULL AND (account_type IS NULL OR account_type IN ('', 'pending'))
                    THEN :req_account_type
                    ELSE account_type
                END,
                account_id = CASE
                    WHEN (account_id IS NULL OR account_id IN ('', 'pending')) AND :bound_phone IS NOT NULL
                    THEN :bound_phone
                    WHEN (account_id IS NULL OR account_id IN ('', 'pending')) AND :bound_email IS NOT NULL
                    THEN :bound_email
                    WHEN (account_id IS NULL OR account_id IN ('', 'pending')) AND :req_account_id IS NOT NULL
                    THEN :req_account_id
                    ELSE account_id
                END,
                recovery_secret_hash = COALESCE(NULLIF(recovery_secret_hash, ''), :recovery_hash),
                activated_at = COALESCE(activated_at, :req_started, :now_ms),
                subscription_started_at = COALESCE(subscription_started_at, :req_started, :now_ms),
                subscription_expires_at = COALESCE(subscription_expires_at, :req_expires),
                remaining_minutes = COALESCE(:req_remaining, remaining_minutes),
                identity_version = COALESCE(identity_version, 1) + 1,
                last_seen_epoch_ms = GREATEST(COALESCE(last_seen_epoch_ms, 0), :now_ms),
                last_seen = NOW(),
                updated_at = NOW()
            WHERE code = :code
        """), {
            **req.model_dump(exclude={"bound_email", "bound_phone", "email", "phone", "account_id", "account_type", "recovery_secret_hash"}),
            "code": code,
            "bound_email": bound_email,
            "bound_phone": bound_phone,
            "req_account_id": req_account_id,
            "req_account_type": req_account_type,
            "recovery_hash": recovery_hash,
            "req_started": req.subscription_started_at,
            "req_expires": req.subscription_expires_at,
            "req_remaining": req.remaining_minutes,
            "now_ms": now_ms,
        })
    else:
        # ═══ إنشاء صف جديد DEV-... ═══
        code = f"DEV-{_uuid.uuid4().hex[:12].upper()}"
        computed_duration = 43200
        if req.subscription_started_at and req.subscription_expires_at:
            diff_ms = int(req.subscription_expires_at) - int(req.subscription_started_at)
            if diff_ms > 0:
                computed_duration = max(1, diff_ms // 60000)

        initial_account_type = req_account_type or (
            "phone" if bound_phone else ("email" if bound_email else "pending")
        )
        initial_account_id = req_account_id or bound_phone or bound_email or None

        db.execute(text("""
            INSERT INTO subscription_codes (
                code, plan_label, is_subscribed, is_active, is_trial, is_lifetime,
                duration_minutes, max_contacts, used_contacts,
                bound_user_id, current_user_id, bound_ip,
                activated_at, expires_at, notes,
                created_at, updated_at,
                device_id, android_id, install_uuid,
                public_ip, local_ip, location_info, device_model,
                os_version, network_type, saved_contacts_count,
                free_contacts_used, free_contacts_limit, free_tier_exhausted,
                app_version, first_seen, last_seen,
                account_status, restore_count,
                account_id, account_type,
                bound_email, bound_phone,
                bound_email_verified_at, bound_phone_verified_at,
                binding_method, binding_updated_at, binding_updated_by,
                recovery_secret_hash,
                identity_version, last_seen_epoch_ms,
                subscription_started_at, subscription_expires_at, remaining_minutes
            ) VALUES (
                :code, 'FREE', TRUE, FALSE, FALSE, FALSE,
                :computed_duration, NULL, 0,
                :user_id, :user_id, :public_ip,
                NULL, NULL, '',
                NOW(), NOW(),
                :device_id, :android_id, :install_uuid,
                :public_ip, :local_ip, :location_info, :device_model,
                :os_version, :network_type, :saved_contacts_count,
                :free_contacts_used, :free_contacts_limit, :free_tier_exhausted,
                :app_version, NOW(), NOW(),
                'active', 0,
                :initial_account_id, :initial_account_type,
                :bound_email, :bound_phone,
                CASE WHEN :bound_email IS NOT NULL THEN :now_ms ELSE NULL END,
                CASE WHEN :bound_phone IS NOT NULL THEN :now_ms ELSE NULL END,
                CASE WHEN (:bound_email IS NOT NULL OR :bound_phone IS NOT NULL)
                     THEN 'app_connect' ELSE NULL END,
                CASE WHEN (:bound_email IS NOT NULL OR :bound_phone IS NOT NULL)
                     THEN :now_ms ELSE NULL END,
                CASE WHEN (:bound_email IS NOT NULL OR :bound_phone IS NOT NULL)
                     THEN :user_id ELSE NULL END,
                :recovery_hash,
                1, :now_ms,
                :req_started, :req_expires, :req_remaining
            )
        """), {
            **req.model_dump(exclude={"bound_email", "bound_phone", "email", "phone", "account_id", "account_type", "recovery_secret_hash"}),
            "code": code,
            "computed_duration": computed_duration,
            "initial_account_id": initial_account_id,
            "initial_account_type": initial_account_type,
            "bound_email": bound_email,
            "bound_phone": bound_phone,
            "recovery_hash": recovery_hash,
            "req_started": req.subscription_started_at or now_ms,
            "req_expires": req.subscription_expires_at,
            "req_remaining": req.remaining_minutes,
            "now_ms": now_ms,
        })

    db.commit()

    # ✅ log_event لا يُسقط الطلب عند الفشل
    try:
        crud.log_event(
            db=db, event_type="DEVICE_CONNECTED", result="success",
            message="اتصال جهاز جديد",
            code=code,
            used_by_user_id=req.user_id,
            used_ip=req.public_ip,
            device_model=req.device_model,
            network_type=req.network_type,
            metadata={
                "bound_email": bound_email,
                "bound_phone": bound_phone,
                "is_new_code": code.startswith("DEV-"),
            },
        )
    except Exception as log_err:
        logger.warning("connect log_event failed (non-fatal): %s", log_err)
        try:
            db.rollback()
        except Exception:
            pass

    return _build_subscription_response(
        db, code,
        status_override="connected",
        message_override="تم الاتصال بنجاح",
    )


@router.post("/subscription/activate", dependencies=[Depends(verify_mobile_key)])
def activate(req: ActivateRequest, db: Session = Depends(get_db)):
    code_clean = req.code.strip().upper()

    row = db.execute(text("""
        SELECT code, account_id, bound_user_id, plan_label,
               activated_at, expires_at, duration_minutes, is_lifetime,
               bound_email, bound_phone, account_status
        FROM subscription_codes
        WHERE code = :code
    """), {"code": code_clean}).fetchone()

    if not row:
        return {
            "valid": False, "is_active": False, "is_subscribed": False,
            "message": "الكود غير موجود",
            "code": code_clean,
        }

    (
        _code_found, account_id_db, bound_user,
        plan_label, _activated_at, expires_at,
        duration_minutes, is_lifetime,
        bound_email_db, bound_phone_db, current_status,
    ) = row

    req_email = _clean_email(req.bound_email) or _clean_email(req.email)
    req_phone = _clean_phone(req.bound_phone) or _clean_phone(req.phone)
    req_account_id = _clean_account_id(req.account_id)
    if not req_phone and _looks_like_phone(req_account_id):
        req_phone = req_account_id

    if bound_email_db and req_email and bound_email_db.strip().lower() != req_email:
        crud.log_event(
            db=db, event_type="CODE_ACTIVATION_FAILED", result="failed",
            message="محاولة تفعيل كود مرتبط بإيميل آخر",
            account_id=req_email, code=code_clean,
            used_by_user_id=req.user_id, used_ip=req.public_ip,
        )
        return {
            "valid": False, "is_active": False, "is_subscribed": False,
            "message": "الكود مستخدم من حساب آخر (إيميل)",
            "code": code_clean,
        }

    if bound_phone_db and req_phone and _phone_digits(bound_phone_db) != _phone_digits(req_phone):
        crud.log_event(
            db=db, event_type="CODE_ACTIVATION_FAILED", result="failed",
            message="محاولة تفعيل كود مرتبط برقم آخر",
            account_id=req_phone, code=code_clean,
            used_by_user_id=req.user_id, used_ip=req.public_ip,
        )
        return {
            "valid": False, "is_active": False, "is_subscribed": False,
            "message": "الكود مستخدم من حساب آخر (رقم)",
            "code": code_clean,
        }

    if account_id_db and req_account_id:
        same_acct = (
            account_id_db.strip().lower() == req_account_id.lower()
            or (
                _looks_like_phone(account_id_db)
                and _looks_like_phone(req_account_id)
                and _phone_digits(account_id_db) == _phone_digits(req_account_id)
            )
        )
        if not same_acct:
            crud.log_event(
                db=db, event_type="CODE_ACTIVATION_FAILED", result="failed",
                message="محاولة تفعيل كود مرتبط بحساب آخر",
                account_id=req_account_id, code=code_clean,
                used_by_user_id=req.user_id, used_ip=req.public_ip,
            )
            return {
                "valid": False, "is_active": False, "is_subscribed": False,
                "message": "الكود مستخدم من حساب آخر",
                "code": code_clean,
            }

    if (bound_user and bound_user != req.user_id
            and not account_id_db
            and not bound_email_db
            and not bound_phone_db):
        crud.log_event(
            db=db, event_type="CODE_ACTIVATION_FAILED", result="failed",
            message="محاولة تفعيل كود مرتبط بجهاز آخر",
            account_id=req_account_id, code=code_clean,
            used_by_user_id=req.user_id, used_ip=req.public_ip,
        )
        return {
            "valid": False, "is_active": False, "is_subscribed": False,
            "message": "الكود مستخدم من جهاز آخر",
            "code": code_clean,
        }

    now_ms = _now_ms()
    started_ms = _activated_at or req.subscription_started_at or now_ms
    expires_ms = expires_at or req.subscription_expires_at
    if not expires_ms and duration_minutes:
        expires_ms = started_ms + (duration_minutes * 60 * 1000)

    recovery_hash = _clean_recovery_hash(req.recovery_secret_hash, req.recovery_secret)
    effective_status = current_status if current_status == "suspended" else "active"
    effective_account_id = req_account_id or req_phone or req_email
    effective_account_type = (
        req.account_type.strip().lower()
        if req.account_type and req.account_type.strip().lower() not in ("", "pending")
        else ("phone" if req_phone else ("email" if req_email else None))
    )

    try:
        db.execute(text("""
            UPDATE subscription_codes SET
                account_id = COALESCE(NULLIF(NULLIF(account_id, ''), 'pending'), :account_id),
                account_type = COALESCE(NULLIF(NULLIF(account_type, ''), 'pending'), :account_type),
                recovery_secret_hash = COALESCE(NULLIF(recovery_secret_hash, ''), :recovery_hash),
                bound_user_id = :user_id,
                current_user_id = :user_id,
                bound_ip = :public_ip,
                bound_email = COALESCE(NULLIF(bound_email, ''), :bound_email),
                bound_phone = COALESCE(NULLIF(bound_phone, ''), :bound_phone),
                bound_email_verified_at = CASE
                    WHEN (bound_email IS NULL OR bound_email = '') AND :bound_email IS NOT NULL
                    THEN :now_ms ELSE bound_email_verified_at END,
                bound_phone_verified_at = CASE
                    WHEN (bound_phone IS NULL OR bound_phone = '') AND :bound_phone IS NOT NULL
                    THEN :now_ms ELSE bound_phone_verified_at END,
                binding_method = COALESCE(
                    NULLIF(binding_method, ''),
                    CASE WHEN (:bound_email IS NOT NULL OR :bound_phone IS NOT NULL)
                         THEN 'app_activate' ELSE NULL END
                ),
                duration_minutes = COALESCE(NULLIF(duration_minutes, 0), :duration_minutes),
                plan_label = COALESCE(NULLIF(plan_label, ''), :plan_label),
                activated_at = COALESCE(activated_at, :now_ms),
                subscription_started_at = COALESCE(subscription_started_at, :now_ms),
                subscription_expires_at = COALESCE(subscription_expires_at, :expires_ms),
                expires_at = COALESCE(expires_at, :expires_ms),
                device_id = :device_id,
                android_id = :android_id,
                install_uuid = :install_uuid,
                public_ip = :public_ip,
                local_ip = :local_ip,
                location_info = :location_info,
                device_model = :device_model,
                os_version = :os_version,
                network_type = :network_type,
                saved_contacts_count = :saved_contacts_count,
                app_version = :app_version,
                is_active = TRUE,
                is_subscribed = TRUE,
                account_status = :effective_status,
                remaining_minutes = CASE
                    WHEN :expires_ms IS NOT NULL
                    THEN GREATEST(0, (:expires_ms - :now_ms) / 60000)
                    ELSE NULL
                END,
                identity_version = COALESCE(identity_version, 1) + 1,
                last_seen_epoch_ms = GREATEST(COALESCE(last_seen_epoch_ms, 0), :now_ms),
                last_seen = NOW(),
                updated_at = NOW()
            WHERE code = :code
        """), {
            **req.model_dump(exclude={"bound_email", "bound_phone", "email", "phone", "account_id", "account_type", "recovery_secret_hash"}),
            "code": code_clean,
            "now_ms": now_ms,
            "expires_ms": expires_ms,
            "duration_minutes": duration_minutes,
            "plan_label": plan_label,
            "account_id": effective_account_id,
            "account_type": effective_account_type,
            "recovery_hash": recovery_hash,
            "bound_email": req_email,
            "bound_phone": req_phone,
            "effective_status": effective_status,
        })
        db.commit()
    except IntegrityError as e:
        db.rollback()
        logger.warning("activate IntegrityError: %s", e)
        raise HTTPException(
            status_code=409,
            detail="تعارض: account_id أو bound_phone/email مرتبط بكود آخر",
        )
    except SQLAlchemyError as e:
        db.rollback()
        logger.error("activate SQLAlchemyError: %s\n%s", e, traceback.format_exc())
        raise HTTPException(status_code=500, detail="خطأ في قاعدة البيانات")

    try:
        crud.log_event(
            db=db, event_type="CODE_ACTIVATED", result="success",
            message="تفعيل كود اشتراك بنجاح",
            account_id=effective_account_id,
            code=code_clean,
            used_by_user_id=req.user_id, used_ip=req.public_ip,
            device_model=req.device_model, network_type=req.network_type,
            duration_minutes=duration_minutes,
            expires_at=expires_ms,
            metadata={
                "plan_label": plan_label,
                "is_lifetime": is_lifetime,
                "bound_email": req_email,
                "bound_phone": req_phone,
            },
        )
    except Exception as log_err:
        logger.warning("activate log_event failed (non-fatal): %s", log_err)

    return _build_subscription_response(
        db, code_clean,
        status_override="activated",
        message_override="تم تفعيل الاشتراك بنجاح",
    )


@router.post("/subscription/verify", dependencies=[Depends(verify_mobile_key)])
def verify(req: VerifyRequest, db: Session = Depends(get_db)):
    code_clean = req.code.strip().upper()
    now_ms = _now_ms()

    exists = db.execute(
        text("SELECT 1 FROM subscription_codes WHERE code = :code"),
        {"code": code_clean},
    ).fetchone()

    if not exists:
        return {
            "valid": False, "is_active": False, "is_subscribed": False,
            "message": "الكود غير موجود",
            "code": code_clean,
        }

    req_phone = _clean_phone(req.bound_phone) or _clean_phone(req.phone)
    req_email = _clean_email(req.bound_email) or _clean_email(req.email)
    req_account_id = _clean_account_id(req.account_id)
    if not req_phone and _looks_like_phone(req_account_id):
        req_phone = req_account_id
    req_account_type = (
        req.account_type.strip().lower()
        if req.account_type and req.account_type.strip().lower() not in ("", "pending")
        else ("phone" if req_phone else ("email" if req_email else None))
    )
    recovery_hash = _clean_recovery_hash(req.recovery_secret_hash)

    db.execute(text("""
        UPDATE subscription_codes SET
            last_seen = NOW(),
            saved_contacts_count = :cnt,
            public_ip = :ip,
            local_ip = :lip,
            device_model = :dm,
            bound_phone = COALESCE(NULLIF(bound_phone, ''), :bound_phone),
            bound_email = COALESCE(NULLIF(bound_email, ''), :bound_email),
            account_id = COALESCE(NULLIF(NULLIF(account_id, ''), 'pending'), :account_id),
            account_type = COALESCE(NULLIF(NULLIF(account_type, ''), 'pending'), :account_type),
            recovery_secret_hash = COALESCE(NULLIF(recovery_secret_hash, ''), :recovery_hash),
            subscription_started_at = COALESCE(:req_started, subscription_started_at),
            subscription_expires_at = COALESCE(:req_expires, subscription_expires_at),
            remaining_minutes = COALESCE(:req_remaining, remaining_minutes),
            last_seen_epoch_ms = GREATEST(COALESCE(last_seen_epoch_ms, 0), :now_ms),
            updated_at = NOW()
        WHERE code = :code
    """), {
        "cnt": req.saved_contacts_count,
        "ip": req.public_ip,
        "lip": req.local_ip,
        "dm": req.device_model,
        "bound_phone": req_phone,
        "bound_email": req_email,
        "account_id": req_account_id or req_phone or req_email,
        "account_type": req_account_type,
        "recovery_hash": recovery_hash,
        "code": code_clean,
        "now_ms": now_ms,
        "req_started": req.subscription_started_at,
        "req_expires": req.subscription_expires_at,
        "req_remaining": req.remaining_minutes,
    })
    db.commit()

    response = _build_subscription_response(db, code_clean)

    sub = crud.get_subscription(db, code_clean)
    if sub:
        if sub.current_user_id and sub.current_user_id != req.user_id:
            response["valid"] = False
            response["is_active"] = False
            response["status"] = "suspended"
            response["message"] = "الحساب مربوط بجهاز آخر — يرجى الاستعادة"
        elif not sub.current_user_id and sub.bound_user_id and sub.bound_user_id != req.user_id:
            response["valid"] = False
            response["is_active"] = False
            response["status"] = "suspended"
            response["message"] = "الحساب مربوط بجهاز آخر — يرجى الاستعادة"

    try:
        crud.log_event(
            db=db, event_type="SUBSCRIPTION_CHECK",
            result=("success" if response["valid"] else "failed"),
            message=response.get("message", ""),
            code=code_clean,
            used_by_user_id=req.user_id,
            used_ip=req.public_ip,
            remaining_minutes=response.get("remaining_minutes"),
            expires_at=response.get("expires_at"),
        )
    except Exception as log_err:
        logger.warning("verify log_event failed (non-fatal): %s", log_err)

    return response


@router.post("/subscription/usage", dependencies=[Depends(verify_mobile_key)])
def usage(req: UsageRequest, db: Session = Depends(get_db)):
    code_clean = req.code.strip().upper()
    now_ms = _now_ms()

    db.execute(text("""
        UPDATE subscription_codes SET
            saved_contacts_count = :used,
            used_contacts = :used,
            subscription_started_at = COALESCE(:req_started, subscription_started_at),
            subscription_expires_at = COALESCE(:req_expires, subscription_expires_at),
            remaining_minutes = COALESCE(:req_remaining, remaining_minutes),
            last_seen_epoch_ms = GREATEST(COALESCE(last_seen_epoch_ms, 0), :now_ms),
            last_seen = NOW(),
            updated_at = NOW()
        WHERE code = :code
    """), {
        "used": req.used_contacts,
        "code": code_clean,
        "now_ms": now_ms,
        "req_started": req.subscription_started_at,
        "req_expires": req.subscription_expires_at,
        "req_remaining": req.remaining_minutes,
    })
    db.commit()

    response = _build_subscription_response(db, code_clean)
    response["message"] = "تم تحديث الاستخدام"
    response["used_contacts"] = req.used_contacts
    return response


@router.post("/subscription/review-request", dependencies=[Depends(verify_mobile_key)])
def review_request(req: ReviewRequest, db: Session = Depends(get_db)):
    code = f"REV-{_uuid.uuid4().hex[:12].upper()}"
    now_ms = _now_ms()

    req_phone = _clean_phone(req.bound_phone) or _clean_phone(req.phone)
    req_account_id = _clean_account_id(req.account_id) or req_phone
    req_account_type = req.account_type or ("phone" if req_phone else None)

    db.execute(text("""
        INSERT INTO subscription_codes (
            code, plan_label, is_subscribed, is_active, is_trial, is_lifetime,
            duration_minutes, max_contacts, used_contacts,
            bound_user_id, current_user_id, bound_ip,
            activated_at, expires_at, notes,
            created_at, updated_at,
            device_id, android_id, install_uuid,
            public_ip, local_ip, location_info, device_model,
            os_version, network_type, saved_contacts_count,
            app_version, first_seen, last_seen,
            account_id, account_type, bound_phone, account_status, restore_count,
            identity_version, last_seen_epoch_ms
        ) VALUES (
            :code, 'طلب مراجعة', FALSE, FALSE, FALSE, FALSE,
            0, NULL, 0,
            :user_id, :user_id, :public_ip,
            NULL, NULL, :notes,
            NOW(), NOW(),
            :device_id, NULL, NULL,
            :public_ip, :local_ip, :location_info, :device_model,
            NULL, NULL, :saved_contacts_count,
            NULL, NOW(), NOW(),
            :account_id, :account_type, :bound_phone, 'active', 0,
            1, :now_ms
        )
    """), {
        **req.model_dump(exclude={"account_id", "account_type", "bound_phone"}),
        "code": code,
        "notes": req.notes or "طلب مراجعة",
        "account_id": req_account_id,
        "account_type": req_account_type,
        "bound_phone": req_phone,
        "now_ms": now_ms,
    })
    db.commit()

    return {
        "valid": True,
        "is_subscribed": False,
        "is_active": False,
        "status": "review_requested",
        "message": "تم استلام طلبك، سيتم مراجعته قريباً",
        "code": code,
        "phone": req_phone,
        "bound_phone": req_phone,
        "account_id": req_account_id,
    }


# ═══════════════════════════════════════════════════════════════════
#  الاستعادة (recovery_code / recovery_secret)
# ═══════════════════════════════════════════════════════════════════

@router.post("/subscription/restore", dependencies=[Depends(verify_mobile_key)])
def restore(req: RestoreRequestMobile, db: Session = Depends(get_db)):
    if req.recovery_code:
        result = crud.restore_by_code(
            db=db,
            raw_code=req.recovery_code,
            current_user_id=req.current_user_id,
            android_id=req.android_id,
            install_uuid=req.install_uuid,
            device_model=req.device_model,
            os_version=req.os_version,
            network_type=req.network_type,
            local_ip=req.local_ip,
            public_ip=req.public_ip,
        )
    elif req.recovery_secret:
        result = crud.restore_by_secret(
            db=db,
            recovery_secret=req.recovery_secret,
            current_user_id=req.current_user_id,
            android_id=req.android_id,
            install_uuid=req.install_uuid,
            device_model=req.device_model,
            os_version=req.os_version,
            network_type=req.network_type,
            local_ip=req.local_ip,
            public_ip=req.public_ip,
        )
    else:
        raise HTTPException(
            status_code=400,
            detail="يجب إرسال recovery_code أو recovery_secret",
        )

    if result["status"] == "not_found":
        raise HTTPException(status_code=404, detail=result["message"])
    return result


@router.post(
    "/subscription/recovery-code/request",
    dependencies=[Depends(verify_mobile_key)],
)
def request_recovery_code(req: RecoveryCodeRequestBody, db: Session = Depends(get_db)):
    sub = crud.get_subscription(db, req.code)
    if not sub:
        raise HTTPException(status_code=404, detail="الكود غير موجود")

    if sub.current_user_id and sub.current_user_id != req.user_id:
        raise HTTPException(status_code=403, detail="هذا الكود لا يخص هذا المستخدم")

    result = crud.issue_recovery_code(
        db=db,
        code=req.code,
        req=schemas.IssueRecoveryCodeRequest(
            method="recovery_code",
            ttl_days=0,
            reason=req.reason or "طلب من التطبيق",
        ),
        admin_id=f"app:{req.user_id}",
        ip_address=None,
    )
    if not result:
        raise HTTPException(status_code=500, detail="فشل إصدار الرمز")

    return {
        "status": "issued",
        "recovery_id": result["recovery_id"],
        "raw_code": result["raw_code"],
        "code_prefix": result["code_prefix"],
        "issued_at": result["issued_at"],
        "method": result["method"],
        "message": "احفظ هذا الرمز في مكان آمن — لن يُعرض مرة أخرى",
    }


# ═══════════════════════════════════════════════════════════════════
#  ⭐ استعادة الهوية بعد الفورمات (عبر رقم الجوال + كود الاستعادة)
# ═══════════════════════════════════════════════════════════════════

@router.post(
    "/subscription/recover-identity",
    response_model=RecoverIdentityResponse,
    dependencies=[Depends(verify_mobile_key)],
)
def recover_identity(req: RecoverIdentityRequest, db: Session = Depends(get_db)):
    now_ms = _now_ms()
    email = _clean_email(req.email)
    phone = _clean_phone(req.phone) or _clean_phone(req.bound_phone)
    phone_digits = _phone_digits(phone)

    if not email and not phone_digits:
        raise HTTPException(status_code=400, detail="يجب إرسال رقم الجوال (phone)")

    row = db.execute(text("""
        SELECT
            code, account_id, account_type, plan_label,
            subscription_expires_at, expires_at, remaining_minutes,
            bound_user_id, current_user_id, bound_email, bound_phone,
            device_model, user_fullname, account_status, restore_count,
            recovery_secret_hash,
            is_active, is_subscribed, is_lifetime, duration_minutes
        FROM subscription_codes
        WHERE
            (:phone_digits != '' AND REPLACE(REPLACE(REPLACE(COALESCE(bound_phone, ''), '+', ''), ' ', ''), '-', '') = :phone_digits)
            OR (:phone_digits != '' AND REPLACE(REPLACE(REPLACE(COALESCE(account_id, ''), '+', ''), ' ', ''), '-', '') = :phone_digits)
            OR (:email IS NOT NULL AND LOWER(COALESCE(bound_email, '')) = :email)
            OR (:email IS NOT NULL AND LOWER(COALESCE(account_id, '')) = :email)
        ORDER BY updated_at DESC
        LIMIT 1
    """), {"email": email, "phone_digits": phone_digits}).fetchone()

    if not row:
        return RecoverIdentityResponse(
            found=False,
            message="لم يتم العثور على حساب مرتبط برقم الجوال هذا",
        )

    m = dict(row._mapping)
    old_user_id = m.get("bound_user_id") or m.get("current_user_id")
    recovery_hash = m.get("recovery_secret_hash")
    effective_phone = m.get("bound_phone") or (
        m.get("account_id") if _looks_like_phone(m.get("account_id")) else None
    )

    if not old_user_id:
        return RecoverIdentityResponse(
            found=False,
            message="الحساب موجود لكن لا يوجد معرف قديم مرتبط به",
        )

    if m.get("current_user_id") == req.current_user_id:
        return RecoverIdentityResponse(
            found=True,
            message="هذا الجهاز مرتبط بالحساب بالفعل — لا حاجة للاستعادة",
            old_user_id=old_user_id,
            account_id=m.get("account_id"),
            account_type=m.get("account_type"),
            account_status=m.get("account_status"),
            plan_label=m.get("plan_label"),
            subscription_expires_at=m.get("subscription_expires_at") or m.get("expires_at"),
            remaining_minutes=m.get("remaining_minutes"),
            device_model=m.get("device_model"),
            user_fullname=m.get("user_fullname"),
            bound_email=m.get("bound_email"),
            bound_phone=effective_phone,
            restore_count=m.get("restore_count") or 0,
            recovery_secret_hash=recovery_hash,
            has_recovery_code=bool(recovery_hash),
            recovery_configured=bool(recovery_hash),
        )

    raw_token = secrets.token_urlsafe(24)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    expires_at = now_ms + 5 * 60 * 1000

    try:
        db.execute(text("""
            INSERT INTO admin_audit_log (
                admin_id, action, target_code, target_account_id,
                field_name, new_value, reason, ip_address, metadata_json, created_at
            ) VALUES (
                'system:recover', 'recover_identity_token', :code, :account_id,
                'confirm_token', :token_hash, 'Token for identity recovery',
                :ip, :meta, NOW()
            )
        """), {
            "code": m.get("code"),
            "account_id": m.get("account_id"),
            "token_hash": token_hash,
            "ip": req.public_ip,
            "meta": json.dumps({
                "expires_at": expires_at,
                "current_user_id": req.current_user_id,
                "old_user_id": old_user_id,
            }),
        })
        db.commit()
    except Exception as e:
        logger.warning("recover_identity token store failed: %s", e)
        try:
            db.rollback()
        except Exception:
            pass

    return RecoverIdentityResponse(
        found=True,
        message="تم العثور على حسابك. يرجى إدخال كود الاستعادة لتأكيد الملكية.",
        old_user_id=old_user_id,
        account_id=m.get("account_id"),
        account_type=m.get("account_type"),
        account_status=m.get("account_status"),
        plan_label=m.get("plan_label"),
        subscription_expires_at=m.get("subscription_expires_at") or m.get("expires_at"),
        remaining_minutes=m.get("remaining_minutes"),
        device_model=m.get("device_model"),
        user_fullname=m.get("user_fullname"),
        bound_email=m.get("bound_email"),
        bound_phone=effective_phone,
        restore_count=m.get("restore_count") or 0,
        confirm_token=raw_token,
        confirm_expires_at=expires_at,
        recovery_secret_hash=recovery_hash,
        has_recovery_code=bool(recovery_hash),
        recovery_configured=bool(recovery_hash),
    )


@router.post(
    "/subscription/recover-identity/confirm",
    response_model=ConfirmRecoverIdentityResponse,
    dependencies=[Depends(verify_mobile_key)],
)
def confirm_recover_identity(
    req: ConfirmRecoverIdentityRequest,
    db: Session = Depends(get_db),
):
    now_ms = _now_ms()

    token_hash = hashlib.sha256(req.confirm_token.strip().encode("utf-8")).hexdigest()
    token_row = db.execute(text("""
        SELECT id, target_code, target_account_id, metadata_json
        FROM admin_audit_log
        WHERE action = 'recover_identity_token'
          AND new_value = :token_hash
        ORDER BY id DESC
        LIMIT 1
    """), {"token_hash": token_hash}).fetchone()

    if not token_row:
        raise HTTPException(status_code=400, detail="رمز التحقق غير صالح")

    token_meta = {}
    try:
        token_meta = json.loads(token_row.metadata_json or "{}")
    except Exception:
        pass

    expires_at = token_meta.get("expires_at", 0)
    if now_ms > expires_at:
        raise HTTPException(status_code=400, detail="انتهت صلاحية الرمز — أعد المحاولة")

    old_user_id = token_meta.get("old_user_id")
    code = token_row.target_code

    if not code:
        raise HTTPException(status_code=400, detail="لم يتم العثور على الحساب")

    sub_row = db.execute(text("""
        SELECT code, account_id, account_status, bound_user_id, current_user_id,
               subscription_expires_at, expires_at, remaining_minutes,
               plan_label, recovery_secret_hash,
               is_active, is_subscribed, is_lifetime
        FROM subscription_codes
        WHERE code = :code
    """), {"code": code}).fetchone()

    if not sub_row:
        raise HTTPException(status_code=404, detail="الحساب غير موجود")

    m = dict(sub_row._mapping)
    stored_hash = (m.get("recovery_secret_hash") or "").strip().lower()
    entered_hash = _clean_recovery_hash(req.recovery_secret_hash, req.recovery_secret)

    if not stored_hash:
        raise HTTPException(
            status_code=400,
            detail="لا يتوفر كود استعادة مسجّل لهذا الحساب في قاعدة البيانات",
        )
    if not entered_hash:
        raise HTTPException(
            status_code=400,
            detail="يجب إرسال كود الاستعادة للتحقق من الملكية",
        )
    if not hmac.compare_digest(entered_hash, stored_hash):
        raise HTTPException(
            status_code=400,
            detail="كود الاستعادة غير صحيح",
        )

    db.execute(text("""
        UPDATE subscription_codes SET
            current_user_id = :new_user_id,
            bound_user_id = COALESCE(NULLIF(bound_user_id, ''), :old_user_id),
            android_id = COALESCE(:android_id, android_id),
            install_uuid = COALESCE(:install_uuid, install_uuid),
            device_model = COALESCE(:device_model, device_model),
            os_version = COALESCE(:os_version, os_version),
            public_ip = COALESCE(:public_ip, public_ip),
            local_ip = COALESCE(:local_ip, local_ip),
            network_type = COALESCE(:network_type, network_type),
            account_status = 'active',
            suspended_at = NULL,
            restore_count = COALESCE(restore_count, 0) + 1,
            last_restored_at = :now_ms,
            identity_version = COALESCE(identity_version, 1) + 1,
            last_seen_epoch_ms = GREATEST(COALESCE(last_seen_epoch_ms, 0), :now_ms),
            last_seen = NOW(),
            updated_at = NOW()
        WHERE code = :code
    """), {
        "new_user_id": req.current_user_id,
        "old_user_id": old_user_id,
        "android_id": req.android_id,
        "install_uuid": req.install_uuid,
        "device_model": req.device_model,
        "os_version": req.os_version,
        "public_ip": req.public_ip,
        "local_ip": req.local_ip,
        "network_type": req.network_type,
        "now_ms": now_ms,
        "code": code,
    })
    db.commit()

    if req.current_user_id:
        try:
            db.execute(text("""
                DELETE FROM subscription_codes
                WHERE code LIKE 'DEV-%'
                  AND current_user_id = :new_user_id
                  AND code <> :real_code
            """), {
                "new_user_id": req.current_user_id,
                "real_code": code,
            })
            db.commit()
        except Exception as del_err:
            logger.warning("cleanup DEV- rows failed: %s", del_err)

    try:
        crud.log_event(
            db=db, event_type="IDENTITY_RECOVERED", result="success",
            message=f"استعادة الهوية: {old_user_id} → {req.current_user_id}",
            account_id=m.get("account_id"),
            code=code,
            used_by_user_id=req.current_user_id,
            used_ip=req.public_ip,
            device_model=req.device_model,
            network_type=req.network_type,
            metadata={
                "old_user_id": old_user_id,
                "new_user_id": req.current_user_id,
            },
        )
    except Exception as log_err:
        logger.warning("confirm_recover log_event failed (non-fatal): %s", log_err)

    try:
        db.execute(
            text("DELETE FROM admin_audit_log WHERE id = :id"),
            {"id": token_row.id},
        )
        db.commit()
    except Exception as del_err:
        logger.warning("delete token row failed: %s", del_err)

    return ConfirmRecoverIdentityResponse(
        success=True,
        message="تم استعادة هويتك بنجاح. جارٍ مزامنة البيانات...",
        old_user_id=old_user_id,
        current_user_id=req.current_user_id,
        account_id=m.get("account_id"),
        account_status="active",
        subscription_expires_at=m.get("subscription_expires_at") or m.get("expires_at"),
        remaining_minutes=m.get("remaining_minutes"),
        plan_label=m.get("plan_label"),
        synced=True,
        recovery_verified=True,
        recovery_secret_hash=stored_hash,
    )


# ═══════════════════════════════════════════════════════════════════
#  تسجيل استخدام كود
# ═══════════════════════════════════════════════════════════════════

@router.post(
    "/mobile/subscriptions/{code}/use",
    dependencies=[Depends(verify_mobile_key)],
)
def log_usage(code: str, req: UsageLogRequest, db: Session = Depends(get_db)):
    user_id = req.user_id or req.device_id
    if not user_id:
        raise HTTPException(status_code=400, detail="user_id أو device_id مطلوب")

    sub = crud.get_subscription(db, code)
    if not sub:
        raise HTTPException(status_code=404, detail="الكود غير موجود")

    bound = sub.current_user_id or sub.bound_user_id
    is_duplicate = bool(bound) and str(bound) != str(user_id)

    crud.log_event(
        db=db,
        event_type="CODE_USED",
        result=("duplicate" if is_duplicate else "success"),
        message=("استخدام من جهاز مختلف" if is_duplicate else "استخدام عادي"),
        account_id=sub.account_id,
        code=code,
        used_by_user_id=user_id,
        used_ip=req.ip,
    )
    return {
        "ok": True,
        "code": code.strip().upper(),
        "used_by_user_id": user_id,
        "bound_user_id": bound,
        "is_duplicate": is_duplicate,
    }


# ═══════════════════════════════════════════════════════════════════
#  جهات الاتصال — من التطبيق
# ═══════════════════════════════════════════════════════════════════

@router.post("/users/{device_id}/contacts", dependencies=[Depends(verify_mobile_key)])
def add_contact_from_app(
    device_id: str,
    c: schemas.ContactCreate,
    db: Session = Depends(get_db),
):
    obj = crud_contacts.add_contact(db, device_id, c)
    return crud_contacts._serialize(obj)


@router.post("/users/{device_id}/contacts/sync", dependencies=[Depends(verify_mobile_key)])
def bulk_sync_contacts(
    device_id: str,
    payload: schemas.ContactBulkCreate,
    db: Session = Depends(get_db),
):
    items = [c.model_dump() for c in payload.contacts]
    added = crud_contacts.bulk_add_contacts(db, device_id, items)
    return {"device_id": device_id, "added": added}


# ═══════════════════════════════════════════════════════════════════
#  ⭐ Alias — توافق مع التطبيق القديم (كان يستدعي /api/clients/sync)
# ═══════════════════════════════════════════════════════════════════

@router.post("/clients/sync", dependencies=[Depends(verify_mobile_key)])
def clients_sync_alias(payload: dict, db: Session = Depends(get_db)):
    """
    Alias قديم لـ /users/{device_id}/contacts/sync.
    التطبيق المحمول القديم كان يستدعي /api/clients/sync مباشرة.
    Body: { "device_id": "...", "contacts": [ ... ] }
    """
    device_id = (payload.get("device_id") or payload.get("user_id") or "").strip()
    if not device_id:
        raise HTTPException(status_code=400, detail="device_id مطلوب")

    contacts_raw = payload.get("contacts") or []
    if not isinstance(contacts_raw, list):
        raise HTTPException(status_code=400, detail="contacts يجب أن تكون قائمة")

    items = []
    for c in contacts_raw:
        if isinstance(c, dict):
            items.append({
                "name": c.get("name"),
                "phone": c.get("phone"),
                "email": c.get("email"),
                "notes": c.get("notes"),
                "account_id": c.get("account_id"),
            })

    added = crud_contacts.bulk_add_contacts(db, device_id, items)
    return {"device_id": device_id, "added": added}
