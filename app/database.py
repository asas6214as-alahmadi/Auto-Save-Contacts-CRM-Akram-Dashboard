# ═══════════════════════════════════════════════════════════════════
#  database.py — النسخة الكاملة (PostgreSQL) — الإصدار 6
#  الجديد:
#   - ON UPDATE CASCADE لـ admin_audit_log_target_code_fkey
#   - backfill account_id آمن (يتجنب التعارض مع NOT EXISTS)
# ═══════════════════════════════════════════════════════════════════

import os
import time
import logging
from sqlalchemy import create_engine, text
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger("uvicorn.error")

DATABASE_URL = os.getenv("DATABASE_URL", "")

engine = None
SessionLocal = None

if not DATABASE_URL:
    logger.error("❌ لم يتم العثور على DATABASE_URL في متغيرات البيئة")
else:
    try:
        engine = create_engine(
            DATABASE_URL,
            pool_pre_ping=True,
            pool_recycle=300,
            pool_size=5,
            max_overflow=10,
        )
        SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
        logger.info("✅ تم إنشاء engine بنجاح")
    except Exception as e:
        logger.error(f"❌ فشل إنشاء الـ engine: {e}")

Base = declarative_base()


# ═══════════════════════════════════════════════════════════════════
#  ترحيلات أعمدة subscription_codes
# ═══════════════════════════════════════════════════════════════════

_SUBSCRIPTION_COLUMN_MIGRATIONS = [
    # ===== أعمدة الجهاز =====
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS device_id TEXT DEFAULT ''",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS android_id TEXT",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS install_uuid TEXT",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS public_ip TEXT",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS local_ip TEXT",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS location_info TEXT",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS device_model TEXT",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS os_version TEXT",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS network_type TEXT",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS saved_contacts_count INT DEFAULT 0",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS free_contacts_used INT DEFAULT 0",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS free_contacts_limit INT DEFAULT 100",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS free_tier_exhausted BOOLEAN DEFAULT FALSE",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS app_version TEXT DEFAULT '1.0'",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS first_seen TIMESTAMPTZ DEFAULT NOW()",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS last_seen TIMESTAMPTZ DEFAULT NOW()",

    # ===== الاسم الرباعي =====
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS user_fullname VARCHAR(120)",

    # ===== الحساب (المرجع الثابت) =====
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS account_id VARCHAR(190)",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS account_type VARCHAR(16)",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS recovery_secret_hash VARCHAR(128)",

    # ===== المعرف الحالي =====
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS current_user_id TEXT",

    # ===== حالة الحساب والاستعادة =====
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS account_status VARCHAR(16) DEFAULT 'active'",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS suspended_at BIGINT",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS restore_requested_at BIGINT",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS last_restored_at BIGINT",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS restore_count INT DEFAULT 0",

    # ===== ملخّص الزمن =====
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS subscription_started_at BIGINT",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS subscription_expires_at BIGINT",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS remaining_minutes BIGINT",

    # ═══════════════════════════════════════════════════════
    #  ربط الإيميل / الرقم
    # ═══════════════════════════════════════════════════════
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS bound_email VARCHAR(190)",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS bound_email_verified_at BIGINT",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS bound_phone VARCHAR(40)",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS bound_phone_verified_at BIGINT",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS binding_method VARCHAR(16)",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS binding_updated_at BIGINT",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS binding_updated_by VARCHAR(120)",

    # ═══════════════════════════════════════════════════════
    #  قفل تفاؤلي + حماية زمنية
    # ═══════════════════════════════════════════════════════
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS identity_version INT DEFAULT 1",
    "ALTER TABLE subscription_codes ADD COLUMN IF NOT EXISTS last_seen_epoch_ms BIGINT",

    # ===== فهارس الاشتراك =====
    "CREATE INDEX IF NOT EXISTS idx_sub_codes_install_uuid ON subscription_codes(install_uuid)",
    "CREATE INDEX IF NOT EXISTS idx_sub_codes_user_id ON subscription_codes(bound_user_id)",
    "CREATE INDEX IF NOT EXISTS idx_sub_codes_current_user_id ON subscription_codes(current_user_id)",
    "CREATE INDEX IF NOT EXISTS idx_sub_codes_public_ip ON subscription_codes(public_ip)",
    "CREATE INDEX IF NOT EXISTS idx_sub_codes_last_seen ON subscription_codes(last_seen DESC)",
    "CREATE INDEX IF NOT EXISTS idx_sub_codes_account_id ON subscription_codes(account_id)",
    "CREATE INDEX IF NOT EXISTS idx_sub_codes_recovery_hash ON subscription_codes(recovery_secret_hash)",
    "CREATE INDEX IF NOT EXISTS ix_sub_fullname ON subscription_codes(user_fullname) WHERE user_fullname IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS ix_sub_account_status ON subscription_codes(account_id, account_status)",

    # ===== فهارس فريدة جزئية =====
    """
    CREATE UNIQUE INDEX IF NOT EXISTS ux_sub_bound_email
    ON subscription_codes(bound_email)
    WHERE bound_email IS NOT NULL
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS ux_sub_bound_phone
    ON subscription_codes(bound_phone)
    WHERE bound_phone IS NOT NULL
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS ux_sub_account_id
    ON subscription_codes(account_id)
    WHERE account_id IS NOT NULL AND account_id <> ''
    """,
]


# ═══════════════════════════════════════════════════════════════════
#  ترحيلات code_usage_logs — ⭐ ON UPDATE CASCADE
# ═══════════════════════════════════════════════════════════════════

_USAGE_LOG_COLUMN_MIGRATIONS = [
    "ALTER TABLE code_usage_logs ADD COLUMN IF NOT EXISTS account_id VARCHAR(190)",
    "ALTER TABLE code_usage_logs ADD COLUMN IF NOT EXISTS event_type VARCHAR(48)",
    "ALTER TABLE code_usage_logs ADD COLUMN IF NOT EXISTS result VARCHAR(16)",
    "ALTER TABLE code_usage_logs ADD COLUMN IF NOT EXISTS device_model TEXT",
    "ALTER TABLE code_usage_logs ADD COLUMN IF NOT EXISTS network_type TEXT",
    "ALTER TABLE code_usage_logs ADD COLUMN IF NOT EXISTS duration_minutes BIGINT",
    "ALTER TABLE code_usage_logs ADD COLUMN IF NOT EXISTS remaining_minutes BIGINT",
    "ALTER TABLE code_usage_logs ADD COLUMN IF NOT EXISTS expires_at BIGINT",
    "ALTER TABLE code_usage_logs ADD COLUMN IF NOT EXISTS message TEXT",
    "ALTER TABLE code_usage_logs ADD COLUMN IF NOT EXISTS metadata_json TEXT",
    "CREATE INDEX IF NOT EXISTS idx_usage_account_time ON code_usage_logs(account_id, used_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_usage_type_time ON code_usage_logs(event_type, used_at DESC)",
    "ALTER TABLE code_usage_logs ALTER COLUMN code DROP NOT NULL",

    # ⭐ إضافة ON UPDATE CASCADE للـ FK
    "ALTER TABLE code_usage_logs DROP CONSTRAINT IF EXISTS code_usage_logs_code_fkey",
    """
    ALTER TABLE code_usage_logs ADD CONSTRAINT code_usage_logs_code_fkey
    FOREIGN KEY (code) REFERENCES subscription_codes(code)
    ON DELETE SET NULL ON UPDATE CASCADE
    """,
]


# ═══════════════════════════════════════════════════════════════════
#  جدول contacts
# ═══════════════════════════════════════════════════════════════════

_CONTACTS_MIGRATIONS = [
    """
    CREATE TABLE IF NOT EXISTS contacts (
        id SERIAL PRIMARY KEY,
        device_id VARCHAR NOT NULL,
        account_id VARCHAR(190),
        name VARCHAR(120),
        phone VARCHAR(40),
        email VARCHAR(120),
        notes TEXT,
        extra_json TEXT,
        saved_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )
    """,
    "ALTER TABLE contacts ADD COLUMN IF NOT EXISTS device_id VARCHAR",
    "ALTER TABLE contacts ADD COLUMN IF NOT EXISTS account_id VARCHAR(190)",
    "ALTER TABLE contacts ADD COLUMN IF NOT EXISTS name VARCHAR(120)",
    "ALTER TABLE contacts ADD COLUMN IF NOT EXISTS phone VARCHAR(40)",
    "ALTER TABLE contacts ADD COLUMN IF NOT EXISTS email VARCHAR(120)",
    "ALTER TABLE contacts ADD COLUMN IF NOT EXISTS notes TEXT",
    "ALTER TABLE contacts ADD COLUMN IF NOT EXISTS extra_json TEXT",
    "ALTER TABLE contacts ADD COLUMN IF NOT EXISTS saved_at TIMESTAMPTZ DEFAULT NOW()",
    "ALTER TABLE contacts ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ DEFAULT NOW()",
    "CREATE INDEX IF NOT EXISTS ix_contacts_device ON contacts(device_id)",
    "CREATE INDEX IF NOT EXISTS ix_contacts_account ON contacts(account_id)",
    "CREATE INDEX IF NOT EXISTS ix_contacts_phone ON contacts(phone)",
    "CREATE INDEX IF NOT EXISTS ix_contacts_device_saved ON contacts(device_id, saved_at DESC)",
    "CREATE INDEX IF NOT EXISTS ix_contacts_account_saved ON contacts(account_id, saved_at DESC)",
]


# ═══════════════════════════════════════════════════════════════════
#  جدول recovery_codes — ⭐ ON UPDATE CASCADE
# ═══════════════════════════════════════════════════════════════════

_RECOVERY_CODES_MIGRATIONS = [
    """
    CREATE TABLE IF NOT EXISTS recovery_codes (
        id SERIAL PRIMARY KEY,
        code VARCHAR NOT NULL REFERENCES subscription_codes(code) ON DELETE CASCADE ON UPDATE CASCADE,
        account_id VARCHAR(190),
        code_hash VARCHAR(128) NOT NULL,
        code_prefix VARCHAR(16) NOT NULL,
        method VARCHAR(16) NOT NULL,
        issued_at BIGINT NOT NULL,
        issued_by VARCHAR(120) NOT NULL,
        expires_at BIGINT,
        used_at BIGINT,
        revoked_at BIGINT,
        revoked_by VARCHAR(120),
        attempt_count INT NOT NULL DEFAULT 0,
        max_attempts INT NOT NULL DEFAULT 5
    )
    """,
    "ALTER TABLE recovery_codes DROP CONSTRAINT IF EXISTS recovery_codes_code_fkey",
    """
    ALTER TABLE recovery_codes ADD CONSTRAINT recovery_codes_code_fkey
    FOREIGN KEY (code) REFERENCES subscription_codes(code)
    ON DELETE CASCADE ON UPDATE CASCADE
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_recovery_code_hash ON recovery_codes(code_hash)",
    "CREATE INDEX IF NOT EXISTS ix_recovery_code_active ON recovery_codes(code, revoked_at, used_at)",
    "CREATE INDEX IF NOT EXISTS ix_recovery_code_account ON recovery_codes(account_id)",
]


# ═══════════════════════════════════════════════════════════════════
#  جدول binding_otps — ⭐ ON UPDATE CASCADE
# ═══════════════════════════════════════════════════════════════════

_BINDING_OTPS_MIGRATIONS = [
    """
    CREATE TABLE IF NOT EXISTS binding_otps (
        id SERIAL PRIMARY KEY,
        code VARCHAR NOT NULL REFERENCES subscription_codes(code) ON DELETE CASCADE ON UPDATE CASCADE,
        channel VARCHAR(8) NOT NULL,
        target VARCHAR(190) NOT NULL,
        otp_hash VARCHAR(128) NOT NULL,
        issued_at BIGINT NOT NULL,
        expires_at BIGINT NOT NULL,
        verified_at BIGINT,
        attempt_count INT NOT NULL DEFAULT 0,
        max_attempts INT NOT NULL DEFAULT 5
    )
    """,
    "ALTER TABLE binding_otps DROP CONSTRAINT IF EXISTS binding_otps_code_fkey",
    """
    ALTER TABLE binding_otps ADD CONSTRAINT binding_otps_code_fkey
    FOREIGN KEY (code) REFERENCES subscription_codes(code)
    ON DELETE CASCADE ON UPDATE CASCADE
    """,
    "CREATE INDEX IF NOT EXISTS ix_binding_otp_code_target ON binding_otps(code, target)",
    "CREATE INDEX IF NOT EXISTS ix_binding_otp_expires ON binding_otps(expires_at)",
]


# ═══════════════════════════════════════════════════════════════════
#  جدول admin_audit_log — ⭐ ON UPDATE CASCADE
# ═══════════════════════════════════════════════════════════════════

_ADMIN_AUDIT_MIGRATIONS = [
    """
    CREATE TABLE IF NOT EXISTS admin_audit_log (
        id SERIAL PRIMARY KEY,
        admin_id VARCHAR(120) NOT NULL,
        action VARCHAR(48) NOT NULL,
        target_code VARCHAR REFERENCES subscription_codes(code) ON DELETE SET NULL ON UPDATE CASCADE,
        target_account_id VARCHAR(190),
        field_name VARCHAR(64),
        old_value TEXT,
        new_value TEXT,
        reason TEXT,
        ip_address VARCHAR,
        metadata_json TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )
    """,
    # ⭐ ترحيل FK القديم (ON DELETE SET NULL فقط) إلى ON UPDATE CASCADE
    "ALTER TABLE admin_audit_log DROP CONSTRAINT IF EXISTS admin_audit_log_target_code_fkey",
    """
    ALTER TABLE admin_audit_log ADD CONSTRAINT admin_audit_log_target_code_fkey
    FOREIGN KEY (target_code) REFERENCES subscription_codes(code)
    ON DELETE SET NULL ON UPDATE CASCADE
    """,
    "CREATE INDEX IF NOT EXISTS ix_admin_audit_admin ON admin_audit_log(admin_id)",
    "CREATE INDEX IF NOT EXISTS ix_admin_audit_action ON admin_audit_log(action)",
    "CREATE INDEX IF NOT EXISTS ix_admin_audit_target_time ON admin_audit_log(target_code, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS ix_admin_audit_action_time ON admin_audit_log(action, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS ix_admin_audit_account ON admin_audit_log(target_account_id)",
]


# ═══════════════════════════════════════════════════════════════════
#  ⭐ dedupe account_id — يحل فشل ux_sub_account_id
# ═══════════════════════════════════════════════════════════════════

def _dedupe_account_id() -> bool:
    """
    يفحص التكرارات في account_id.
    عند وجود تكرار:
      - يحتفظ بالصف الأقدم (created_at الأصغر).
      - يفرّغ account_id من الصفوف الأخرى (account_id = NULL).
    """
    if engine is None:
        return False
    try:
        with engine.connect() as conn:
            duplicates = conn.execute(text("""
                SELECT LOWER(account_id) AS norm,
                       ARRAY_AGG(code ORDER BY created_at ASC, code ASC) AS codes
                FROM subscription_codes
                WHERE account_id IS NOT NULL
                  AND account_id <> ''
                  AND account_id <> 'pending'
                GROUP BY 1
                HAVING COUNT(*) > 1
            """)).fetchall()

            if not duplicates:
                logger.info("✅ لا توجد تكرارات في account_id")
                return True

            for norm, codes in duplicates:
                keep_code = codes[0]
                to_clear = codes[1:]
                logger.warning(
                    f"⚠️ تكرار account_id '{norm}': الاحتفاظ بـ '{keep_code}'، "
                    f"إفراغ account_id من: {to_clear}"
                )
                for code in to_clear:
                    conn.execute(text("""
                        UPDATE subscription_codes
                        SET account_id = NULL, updated_at = NOW()
                        WHERE code = :c
                    """), {"c": code})
                    conn.commit()
                    logger.info(f"🧹 أُفرغ account_id من الصف: {code}")

            logger.info("✅ dedupe account_id")
            return True
    except Exception as e:
        logger.error(f"❌ فشل dedupe account_id: {e}")
        return False


# ═══════════════════════════════════════════════════════════════════
#  ⭐ dedupe bound_phone — بمنطق موحّد (يطابق _normalize_phones)
# ═══════════════════════════════════════════════════════════════════

def _dedupe_bound_phone() -> bool:
    """
    يفحص التكرارات في bound_phone بعد التطبيع الكامل (مطابق لـ _normalize_phones).
    عند وجود تكرار:
      - يحتفظ بالصف الأقدم (created_at الأصغر).
      - يفرّغ bound_phone من الصفوف الأخرى.
    """
    if engine is None:
        return False
    try:
        with engine.connect() as conn:
            duplicates = conn.execute(text("""
                SELECT
                    CASE
                        WHEN REGEXP_REPLACE(bound_phone, '[^0-9]', '', 'g') LIKE '967%'
                            THEN '+' || REGEXP_REPLACE(bound_phone, '[^0-9]', '', 'g')
                        WHEN REGEXP_REPLACE(bound_phone, '[^0-9]', '', 'g') LIKE '0%'
                            THEN '+967' || SUBSTRING(REGEXP_REPLACE(bound_phone, '[^0-9]', '', 'g') FROM 2)
                        ELSE '+967' || REGEXP_REPLACE(bound_phone, '[^0-9]', '', 'g')
                    END AS norm,
                    ARRAY_AGG(code ORDER BY created_at ASC, code ASC) AS codes
                FROM subscription_codes
                WHERE bound_phone IS NOT NULL AND bound_phone <> ''
                GROUP BY 1
                HAVING COUNT(*) > 1
            """)).fetchall()

            if not duplicates:
                logger.info("✅ لا توجد تكرارات في bound_phone")
                return True

            for norm, codes in duplicates:
                keep_code = codes[0]
                to_clear = codes[1:]
                logger.warning(
                    f"⚠️ تكرار bound_phone '{norm}': الاحتفاظ بـ '{keep_code}'، "
                    f"إفراغ bound_phone من: {to_clear}"
                )
                for code in to_clear:
                    conn.execute(text("""
                        UPDATE subscription_codes
                        SET bound_phone = NULL, bound_phone_verified_at = NULL,
                            updated_at = NOW()
                        WHERE code = :c
                    """), {"c": code})
                    conn.commit()
                    logger.info(f"🧹 أُفرغ bound_phone من الصف: {code}")

            logger.info("✅ dedupe bound_phone")
            return True
    except Exception as e:
        logger.error(f"❌ فشل dedupe bound_phone: {e}")
        return False


# ═══════════════════════════════════════════════════════════════════
#  ترحيل توحيد bound_phone (بعد dedupe)
# ═══════════════════════════════════════════════════════════════════

_PHONE_NORMALIZATION_MIGRATIONS = [
    """
    UPDATE subscription_codes
    SET bound_phone = '+967' || REGEXP_REPLACE(bound_phone, '[^0-9]', '', 'g')
    WHERE bound_phone IS NOT NULL
      AND bound_phone <> ''
      AND REGEXP_REPLACE(bound_phone, '[^0-9]', '', 'g') NOT LIKE '967%'
      AND LENGTH(REGEXP_REPLACE(bound_phone, '[^0-9]', '', 'g')) >= 7
    """,
    """
    UPDATE subscription_codes
    SET bound_phone = '+' || REGEXP_REPLACE(bound_phone, '[^0-9]', '', 'g')
    WHERE bound_phone IS NOT NULL
      AND bound_phone <> ''
      AND REGEXP_REPLACE(bound_phone, '[^0-9]', '', 'g') LIKE '967%'
      AND bound_phone NOT LIKE '+%'
    """,
]


# ═══════════════════════════════════════════════════════════════════
#  ⭐ ترحيل بيانات قديمة (backfill) — account_id آمن
# ═══════════════════════════════════════════════════════════════════

_DATA_BACKFILL_MIGRATIONS = [
    """
    UPDATE subscription_codes
    SET current_user_id = bound_user_id
    WHERE current_user_id IS NULL AND bound_user_id IS NOT NULL
    """,
    # ⭐ backfill account_id مع تجنب التعارض
    """
    UPDATE subscription_codes sc
    SET account_id = sc.bound_user_id
    WHERE sc.account_id IS NULL
      AND sc.bound_user_id IS NOT NULL
      AND NOT EXISTS (
          SELECT 1 FROM subscription_codes other
          WHERE other.code <> sc.code
            AND other.account_id = sc.bound_user_id
      )
    """,
    """
    UPDATE subscription_codes
    SET account_type = 'pending'
    WHERE account_type IS NULL
    """,
    """
    UPDATE subscription_codes
    SET account_status = 'active'
    WHERE account_status IS NULL
    """,
    """
    UPDATE subscription_codes
    SET restore_count = 0
    WHERE restore_count IS NULL
    """,
    """
    UPDATE subscription_codes
    SET subscription_expires_at = expires_at
    WHERE subscription_expires_at IS NULL AND expires_at IS NOT NULL
    """,
    """
    UPDATE subscription_codes
    SET subscription_started_at = activated_at
    WHERE subscription_started_at IS NULL AND activated_at IS NOT NULL
    """,
    """
    UPDATE subscription_codes
    SET identity_version = 1
    WHERE identity_version IS NULL
    """,
    """
    UPDATE subscription_codes
    SET last_seen_epoch_ms = (EXTRACT(EPOCH FROM COALESCE(last_seen, NOW())) * 1000)::BIGINT
    WHERE last_seen_epoch_ms IS NULL
    """,
]


# ═══════════════════════════════════════════════════════════════════
#  دوال التنفيذ
# ═══════════════════════════════════════════════════════════════════

def _run_migrations(title: str, statements: list[str], required_table: str = None) -> bool:
    """مشغّل عام آمن: ينفّذ كل أمر في معاملة مستقلة."""
    if engine is None:
        return False
    try:
        with engine.connect() as conn:
            if required_table:
                exists = conn.execute(
                    text("SELECT to_regclass(:t)"), {"t": required_table}
                ).scalar()
                if not exists:
                    logger.warning(f"⚠️ جدول {required_table} غير موجود — تخطّي {title}")
                    return True

            for stmt in statements:
                try:
                    conn.execute(text(stmt))
                    conn.commit()
                except Exception as inner:
                    conn.rollback()
                    logger.warning(f"⚠️ تخطّي ({title}): {inner}")

        logger.info(f"✅ {title}")
        return True
    except Exception as e:
        logger.error(f"❌ فشل {title}: {e}")
        return False


def _ensure_subscription_columns() -> bool:
    return _run_migrations(
        "أعمدة subscription_codes", _SUBSCRIPTION_COLUMN_MIGRATIONS
    )


def _ensure_usage_log_columns() -> bool:
    return _run_migrations(
        "أعمدة code_usage_logs",
        _USAGE_LOG_COLUMN_MIGRATIONS,
        required_table="code_usage_logs",
    )


def _ensure_contacts_table() -> bool:
    return _run_migrations("جدول contacts", _CONTACTS_MIGRATIONS)


def _ensure_recovery_codes_table() -> bool:
    return _run_migrations("جدول recovery_codes", _RECOVERY_CODES_MIGRATIONS)


def _ensure_binding_otps_table() -> bool:
    return _run_migrations("جدول binding_otps", _BINDING_OTPS_MIGRATIONS)


def _ensure_admin_audit_table() -> bool:
    return _run_migrations("جدول admin_audit_log", _ADMIN_AUDIT_MIGRATIONS)


def _normalize_phones() -> bool:
    return _run_migrations("توحيد bound_phone", _PHONE_NORMALIZATION_MIGRATIONS)


def _backfill_data() -> bool:
    return _run_migrations("backfill البيانات القديمة", _DATA_BACKFILL_MIGRATIONS)


# ═══════════════════════════════════════════════════════════════════
#  الفحص والتهيئة
# ═══════════════════════════════════════════════════════════════════

def check_db_connection() -> tuple[bool, str]:
    if engine is None:
        return False, "لم يتم إعداد DATABASE_URL"
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True, ""
    except OperationalError as e:
        return False, f"تعذّر الاتصال بقاعدة البيانات: {e.orig}"
    except SQLAlchemyError as e:
        return False, f"خطأ في قاعدة البيانات: {str(e)}"
    except Exception as e:
        return False, f"خطأ غير متوقع: {str(e)}"


def init_db(max_retries: int = 10, delay: int = 3) -> bool:
    if engine is None:
        logger.error("❌ لا يمكن تهيئة قاعدة البيانات: engine غير موجود")
        return False

    for attempt in range(1, max_retries + 1):
        ok, err = check_db_connection()
        if ok:
            try:
                from . import models  # noqa
                Base.metadata.create_all(bind=engine)
                logger.info("✅ تم الاتصال بقاعدة البيانات وإنشاء الجداول")

                # ⭐ ترتيب التنفيذ مهم:
                # 1) dedupe account_id قبل إنشاء ux_sub_account_id
                _dedupe_account_id()
                # 2) أعمدة subscription_codes (يشمل إنشاء الفهارس الفريدة)
                _ensure_subscription_columns()
                # 3) dedupe bound_phone (بالمنطق الموحّد)
                _dedupe_bound_phone()
                # 4) توحيد bound_phone
                _normalize_phones()
                # 5) بقية الجداول
                _ensure_usage_log_columns()
                _ensure_contacts_table()
                _ensure_recovery_codes_table()
                _ensure_binding_otps_table()
                _ensure_admin_audit_table()
                # 6) backfill
                _backfill_data()

                return True
            except Exception as e:
                logger.error(f"❌ فشل إنشاء الجداول: {e}")
                return False
        else:
            logger.warning(f"⚠️ محاولة {attempt}/{max_retries} فشلت: {err}")
            if attempt < max_retries:
                time.sleep(delay)

    logger.error("❌ تعذّر الاتصال بقاعدة البيانات بعد كل المحاولات")
    return False


def get_db():
    from fastapi import HTTPException, status

    if SessionLocal is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="قاعدة البيانات غير متاحة: لم يتم إعداد الاتصال.",
        )
    db = SessionLocal()
    try:
        db.execute(text("SELECT 1"))
    except (OperationalError, SQLAlchemyError) as e:
        db.close()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"تعذّر الاتصال بقاعدة البيانات: {e.__class__.__name__}",
        )
    try:
        yield db
    finally:
        db.close()
