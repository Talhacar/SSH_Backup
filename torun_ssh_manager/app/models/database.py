"""
app/models/database.py
──────────────────────
Torun Metal NOC — Veritabanı Motoru

* SQLite — taşınabilir (portable) tek dosya: network_manager.db
* Migration güvenli: mevcut tablo varsa ALTER TABLE ile yeni kolonlar eklenir,
  tablolar veya kayıtlar SİLİNMEZ.
* Desteklenen migration adımları:
    1. devices.auth_profile_id  — v2 ile eklendi
    2. backup_schedules.save_path — v3 ile eklendi (sütun eksikse eklenir)
"""

import logging
from pathlib import Path
from typing import Generator

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

logger = logging.getLogger(__name__)

# ── Yol hesaplama ─────────────────────────────────────────────────────────────
# Bu dosya: app/models/database.py  →  proje kökü iki üst dizin
ROOT_DIR: Path = Path(__file__).resolve().parent.parent.parent
DB_PATH: Path  = ROOT_DIR / "network_manager.db"
SQLALCHEMY_DATABASE_URL: str = f"sqlite:///{DB_PATH}"

# ── Engine & Session ──────────────────────────────────────────────────────────
engine = create_engine(
    SQLALCHEMY_DATABASE_URL,
    connect_args={"check_same_thread": False},
    pool_pre_ping=True,
)

SessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=engine,
)


# ── Migration Yardımcıları ────────────────────────────────────────────────────

def _column_exists(conn, table: str, column: str) -> bool:
    """SQLite PRAGMA ile sütun varlığını kontrol eder."""
    result = conn.execute(text(f"PRAGMA table_info({table})"))
    return any(row[1] == column for row in result.fetchall())


def _safe_migrate(conn) -> None:
    """
    Tüm migration adımlarını sırayla uygular.
    Her adım kendi try/except bloğuna sahiptir — biri başarısız olsa
    diğerleri çalışmaya devam eder.
    """
    # ── 1. devices.auth_profile_id ────────────────────────────────────────────
    try:
        if not _column_exists(conn, "devices", "auth_profile_id"):
            conn.execute(text(
                "ALTER TABLE devices "
                "ADD COLUMN auth_profile_id INTEGER REFERENCES auth_profiles(id)"
            ))
            conn.commit()
            logger.info("Migration ✓  devices.auth_profile_id eklendi.")
    except Exception as exc:
        logger.debug("Migration — devices.auth_profile_id: %s", exc)

    # ── 2. backup_schedules.save_path ─────────────────────────────────────────
    try:
        if not _column_exists(conn, "backup_schedules", "save_path"):
            conn.execute(text(
                "ALTER TABLE backup_schedules "
                "ADD COLUMN save_path TEXT NOT NULL DEFAULT ''"
            ))
            conn.commit()
            logger.info("Migration ✓  backup_schedules.save_path eklendi.")
    except Exception as exc:
        logger.debug("Migration — backup_schedules.save_path: %s", exc)

    # ── 3. backup_schedules.is_active (güvenlik) ──────────────────────────────
    try:
        if not _column_exists(conn, "backup_schedules", "is_active"):
            conn.execute(text(
                "ALTER TABLE backup_schedules "
                "ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1"
            ))
            conn.commit()
            logger.info("Migration ✓  backup_schedules.is_active eklendi.")
    except Exception as exc:
        logger.debug("Migration — backup_schedules.is_active: %s", exc)


# ── Public API ────────────────────────────────────────────────────────────────

def init_db() -> None:
    """
    Uygulama başlangıcında çağrılır (lifespan).
    1. Yeni tabloları oluşturur (mevcut tablolara dokunmaz).
    2. Gerekli migration adımlarını uygular.
    """
    from app.models.schemas import Base  # geç import — döngüsel bağımlılık önlemi

    Base.metadata.create_all(bind=engine)
    logger.info("Veritabanı tabloları kontrol edildi/oluşturuldu: %s", DB_PATH)

    with engine.begin() as conn:
        _safe_migrate(conn)


def get_db() -> Generator[Session, None, None]:
    """FastAPI Depends() ile kullanılan veritabanı oturumu üreticisi."""
    db: Session = SessionLocal()
    try:
        yield db
    finally:
        db.close()