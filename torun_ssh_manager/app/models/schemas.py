"""
app/models/schemas.py
─────────────────────
Torun Metal NOC — SQLAlchemy ORM Modelleri

Tablolar:
  AdminUser       — Web panel kullanıcıları (ileride genişletilebilir)
  AuthProfile     — Paylaşımlı SSH kimlik profilleri
  SavedCommand    — Yeniden kullanılabilir komut şablonları
  Device          — Ağ cihazları envanteri
  SessionLog      — SSH komut/bağlantı geçmişi
  BackupSchedule  — APScheduler ile çalışan zamanlanmış yedekleme görevleri
"""

from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String
from sqlalchemy.ext.declarative import declarative_base

Base = declarative_base()


class AdminUser(Base):
    __tablename__ = "admin_users"

    id                 = Column(Integer, primary_key=True, index=True)
    username           = Column(String, unique=True)
    encrypted_password = Column(String)
    global_ssh_user    = Column(String, nullable=True)
    global_ssh_pass    = Column(String, nullable=True)


class AuthProfile(Base):
    __tablename__ = "auth_profiles"

    id                 = Column(Integer, primary_key=True, index=True)
    name               = Column(String, unique=True, nullable=False)
    username           = Column(String, nullable=False, default="")
    encrypted_password = Column(String, nullable=False, default="")


class SavedCommand(Base):
    __tablename__ = "saved_commands"

    id           = Column(Integer, primary_key=True, index=True)
    name         = Column(String, unique=True, nullable=False)
    command_text = Column(String, nullable=False)


class Device(Base):
    __tablename__ = "devices"

    id                 = Column(Integer, primary_key=True, index=True)
    group_name         = Column(String, default="Genel")
    name               = Column(String)
    ip_address         = Column(String, unique=True)
    device_type        = Column(String)
    username           = Column(String)
    encrypted_password = Column(String)
    # auth_profile_id — migration güvenli: database.py _safe_migrate ile eklenir
    auth_profile_id    = Column(
        Integer,
        ForeignKey("auth_profiles.id", ondelete="SET NULL"),
        nullable=True,
    )


class SessionLog(Base):
    __tablename__ = "session_logs"

    id               = Column(Integer, primary_key=True, index=True)
    device_id        = Column(Integer, ForeignKey("devices.id"))
    timestamp        = Column(DateTime, default=datetime.utcnow)
    command_executed = Column(String)
    status           = Column(String)


class BackupSchedule(Base):
    """
    Zamanlanmış yedekleme görevleri.

    schedule_type    : 'daily' | 'weekly'
    day_of_week      : 0=Pazartesi … 6=Pazar  (yalnızca 'weekly' için anlamlı)
    time_str         : 'HH:MM'  —  örn. '02:30'
    device_ids       : JSON dizisi  —  örn. '[1, 3, 7]'
    command_key      : 'running_config' | 'full_config' | 'port_status' |
                       'arp' | 'mac_table' | 'saved_command'
    saved_command_id : SavedCommand.id  (yalnızca command_key='saved_command' ise)
    save_path        : boş string → varsayılan Backups/ dizini kullanılır
    is_active        : False yapılırsa zamanlayıcıdan anında kaldırılır
    """

    __tablename__ = "backup_schedules"

    id               = Column(Integer, primary_key=True, index=True)
    name             = Column(String, nullable=False)
    schedule_type    = Column(String, nullable=False, default="daily")    # 'daily' | 'weekly'
    day_of_week      = Column(Integer, nullable=True)                      # 0-6, weekly için
    time_str         = Column(String, nullable=False, default="02:00")     # 'HH:MM'
    device_ids       = Column(String, nullable=False, default="[]")        # JSON string
    command_key      = Column(String, nullable=False, default="running_config")
    saved_command_id = Column(
        Integer,
        ForeignKey("saved_commands.id", ondelete="SET NULL"),
        nullable=True,
    )
    save_path        = Column(String, nullable=False, default="")
    is_active        = Column(Boolean, nullable=False, default=True)
    created_at       = Column(DateTime, default=datetime.utcnow)