"""
app/routers/api.py
──────────────────
Torun Metal NOC — REST API Yönlendirici

Uç Noktalar:
  /api/devices            — Cihaz CRUD
  /api/auth-profiles      — Kimlik Profili CRUD
  /api/saved-commands     — Kayıtlı Komut CRUD
  /api/logs               — Session Log okuma / temizleme
  /api/settings/*         — Global kimlik, web admin, yedekleme klasörü
  /api/schedules          — Zamanlanmış Görev CRUD + toggle
"""

import configparser
import datetime
import json
import os
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, field_validator
from sqlalchemy.orm import Session

from app.core.config import runtime_state
from app.models.database import get_db
from app.models.schemas import (
    AuthProfile,
    BackupSchedule,
    Device,
    SavedCommand,
    SessionLog,
)

router = APIRouter(prefix="/api")


# ══════════════════════════════════════════════════════════════════════════════
# Pydantic Şemaları (Request Body)
# ══════════════════════════════════════════════════════════════════════════════

class DeviceCreate(BaseModel):
    group_name:         Optional[str] = "Genel"
    name:               str
    ip_address:         str
    device_type:        str
    username:           Optional[str] = ""
    encrypted_password: Optional[str] = ""
    auth_profile_id:    Optional[int] = None


class GlobalCredsUpdate(BaseModel):
    user:     str
    password: str


class WebAdminUpdate(BaseModel):
    user:     str
    password: str


class BackupPathUpdate(BaseModel):
    path: str


class AuthProfileCreate(BaseModel):
    name:     str
    username: str
    password: str


class SavedCommandCreate(BaseModel):
    name:         str
    command_text: str


class BackupScheduleCreate(BaseModel):
    """
    Yeni zamanlanmış görev oluşturma şeması.

    schedule_type    : 'daily' | 'weekly'
    day_of_week      : 0-6 (0=Pazartesi), yalnızca weekly için zorunlu
    time_str         : 'HH:MM' formatında saat  — örn. '03:00'
    device_ids       : yedeklenecek cihaz ID listesi
    command_key      : 'running_config' | 'full_config' | 'port_status' |
                       'arp' | 'mac_table' | 'saved_command'
    saved_command_id : command_key='saved_command' ise SavedCommand.id
    save_path        : kayıt klasörü; boş → varsayılan Backups/
    """
    name:             str
    schedule_type:    str            = "daily"
    day_of_week:      Optional[int]  = None
    time_str:         str            = "02:00"
    device_ids:       List[int]
    command_key:      str            = "running_config"
    saved_command_id: Optional[int]  = None
    save_path:        Optional[str]  = ""

    @field_validator("schedule_type")
    @classmethod
    def validate_schedule_type(cls, v: str) -> str:
        if v not in ("daily", "weekly"):
            raise ValueError("schedule_type 'daily' veya 'weekly' olmalıdır.")
        return v

    @field_validator("time_str")
    @classmethod
    def validate_time_str(cls, v: str) -> str:
        try:
            parts = v.strip().split(":")
            assert len(parts) == 2
            h, m = int(parts[0]), int(parts[1])
            assert 0 <= h <= 23 and 0 <= m <= 59
        except Exception:
            raise ValueError("time_str 'HH:MM' formatında olmalıdır (örn. '02:30').")
        return v.strip()

    @field_validator("day_of_week")
    @classmethod
    def validate_day_of_week(cls, v: Optional[int]) -> Optional[int]:
        if v is not None and not (0 <= v <= 6):
            raise ValueError("day_of_week 0 (Pazartesi) ile 6 (Pazar) arasında olmalıdır.")
        return v


# ══════════════════════════════════════════════════════════════════════════════
# Cihaz CRUD
# ══════════════════════════════════════════════════════════════════════════════

@router.get("/devices")
def get_devices(db: Session = Depends(get_db)):
    return db.query(Device).order_by(Device.group_name, Device.name).all()


@router.post("/devices", status_code=201)
def create_device(device: DeviceCreate, db: Session = Depends(get_db)):
    if db.query(Device).filter(Device.ip_address == device.ip_address).first():
        raise HTTPException(status_code=400, detail="Bu IP adresi zaten kayıtlı.")
    new_device = Device(**device.model_dump())
    db.add(new_device)
    db.commit()
    db.refresh(new_device)
    return new_device


@router.put("/devices/{device_id}")
def update_device(device_id: int, device: DeviceCreate, db: Session = Depends(get_db)):
    db_device = db.query(Device).filter(Device.id == device_id).first()
    if not db_device:
        raise HTTPException(status_code=404, detail="Cihaz bulunamadı.")
    for field, value in device.model_dump().items():
        setattr(db_device, field, value)
    db.commit()
    db.refresh(db_device)
    return db_device


@router.delete("/devices/{device_id}")
def delete_device(device_id: int, db: Session = Depends(get_db)):
    device = db.query(Device).filter(Device.id == device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Cihaz bulunamadı.")
    db.delete(device)
    db.commit()
    return {"success": True, "message": "Cihaz silindi."}


# ══════════════════════════════════════════════════════════════════════════════
# Kimlik Profilleri CRUD
# ══════════════════════════════════════════════════════════════════════════════

@router.get("/auth-profiles")
def get_auth_profiles(db: Session = Depends(get_db)):
    return db.query(AuthProfile).all()


@router.post("/auth-profiles")
def create_auth_profile(profile: AuthProfileCreate, db: Session = Depends(get_db)):
    if db.query(AuthProfile).filter(AuthProfile.name == profile.name).first():
        raise HTTPException(status_code=400, detail="Bu isimde bir profil zaten var.")
    new_prof = AuthProfile(
        name=profile.name,
        username=profile.username,
        encrypted_password=profile.password,
    )
    db.add(new_prof)
    db.commit()
    db.refresh(new_prof)
    return new_prof


@router.delete("/auth-profiles/{prof_id}")
def delete_auth_profile(prof_id: int, db: Session = Depends(get_db)):
    prof = db.query(AuthProfile).filter(AuthProfile.id == prof_id).first()
    if not prof:
        raise HTTPException(status_code=404, detail="Profil bulunamadı.")
    # Bu profile bağlı cihazların referansını temizle
    for d in db.query(Device).filter(Device.auth_profile_id == prof_id).all():
        d.auth_profile_id = None
    db.delete(prof)
    db.commit()
    return {"success": True}


# ══════════════════════════════════════════════════════════════════════════════
# Kayıtlı Komutlar CRUD
# ══════════════════════════════════════════════════════════════════════════════

@router.get("/saved-commands")
def get_saved_commands(db: Session = Depends(get_db)):
    return db.query(SavedCommand).all()


@router.post("/saved-commands")
def create_saved_command(cmd: SavedCommandCreate, db: Session = Depends(get_db)):
    if db.query(SavedCommand).filter(SavedCommand.name == cmd.name).first():
        raise HTTPException(status_code=400, detail="Bu isimde bir komut zaten var.")
    new_cmd = SavedCommand(name=cmd.name, command_text=cmd.command_text)
    db.add(new_cmd)
    db.commit()
    db.refresh(new_cmd)
    return new_cmd


@router.delete("/saved-commands/{cmd_id}")
def delete_saved_command(cmd_id: int, db: Session = Depends(get_db)):
    cmd = db.query(SavedCommand).filter(SavedCommand.id == cmd_id).first()
    if not cmd:
        raise HTTPException(status_code=404, detail="Komut bulunamadı.")
    db.delete(cmd)
    db.commit()
    return {"success": True}


# ══════════════════════════════════════════════════════════════════════════════
# Session Logları
# ══════════════════════════════════════════════════════════════════════════════

@router.get("/logs")
def get_logs(limit: int = 100, db: Session = Depends(get_db)):
    return (
        db.query(SessionLog)
        .order_by(SessionLog.timestamp.desc())
        .limit(limit)
        .all()
    )


@router.delete("/logs")
def clear_logs(db: Session = Depends(get_db)):
    count = db.query(SessionLog).delete()
    db.commit()
    return {"success": True, "deleted": count}


# ══════════════════════════════════════════════════════════════════════════════
# Ayarlar — Global SSH Kimliği
# ══════════════════════════════════════════════════════════════════════════════

@router.post("/settings/credentials")
def save_credentials(data: GlobalCredsUpdate):
    runtime_state.save_credentials(data.user, data.password)
    return {"success": True, "message": "Global kimlik bilgileri config.ini'ye kaydedildi."}


@router.get("/settings/credentials")
def get_credentials():
    runtime_state.load_credentials()
    return {
        "user":         runtime_state.global_ssh_user,
        "has_password": bool(runtime_state.global_ssh_pass),
    }


# ══════════════════════════════════════════════════════════════════════════════
# Ayarlar — Web Panel Kimliği
# ══════════════════════════════════════════════════════════════════════════════

@router.post("/settings/webadmin")
def save_webadmin(data: WebAdminUpdate):
    cfg = configparser.ConfigParser()
    cfg_path = str(runtime_state.config_file)
    if os.path.exists(cfg_path):
        cfg.read(cfg_path, encoding="utf-8")
    if not cfg.has_section("WEB_ADMIN"):
        cfg.add_section("WEB_ADMIN")
    cfg.set("WEB_ADMIN", "user", data.user)
    cfg.set("WEB_ADMIN", "pass", data.password)
    with open(cfg_path, "w", encoding="utf-8") as f:
        cfg.write(f)
    return {"success": True, "message": "Web paneli giriş bilgileri güncellendi."}


# ══════════════════════════════════════════════════════════════════════════════
# Ayarlar — Yedekleme Klasörü
# ══════════════════════════════════════════════════════════════════════════════

@router.post("/settings/backup-path")
def save_backup_path(data: BackupPathUpdate):
    cfg = configparser.ConfigParser()
    cfg_path = str(runtime_state.config_file)
    if os.path.exists(cfg_path):
        cfg.read(cfg_path, encoding="utf-8")
    if not cfg.has_section("BACKUP"):
        cfg.add_section("BACKUP")
    clean_path = data.path.strip()
    cfg.set("BACKUP", "backup_path", clean_path)
    with open(cfg_path, "w", encoding="utf-8") as f:
        cfg.write(f)
    msg = (
        f"Yedekleme klasörü '{clean_path}' olarak ayarlandı."
        if clean_path
        else "Özel yol temizlendi — varsayılan Backups/ kullanılacak."
    )
    return {"success": True, "message": msg, "path": clean_path}


@router.get("/settings/backup-path")
def get_backup_path():
    cfg = configparser.ConfigParser()
    cfg_path = str(runtime_state.config_file)
    if os.path.exists(cfg_path):
        cfg.read(cfg_path, encoding="utf-8")
        path = cfg.get("BACKUP", "backup_path", fallback="").strip()
    else:
        path = ""
    return {"path": path}


# ══════════════════════════════════════════════════════════════════════════════
# Zamanlanmış Görevler CRUD
# ══════════════════════════════════════════════════════════════════════════════

@router.get("/schedules")
def get_schedules(db: Session = Depends(get_db)):
    """Tüm zamanlanmış görevleri döner. device_ids liste olarak parse edilir."""
    schedules = db.query(BackupSchedule).order_by(BackupSchedule.id).all()
    result = []
    for s in schedules:
        try:
            device_ids = json.loads(s.device_ids or "[]")
        except (json.JSONDecodeError, TypeError):
            device_ids = []
        result.append({
            "id":               s.id,
            "name":             s.name,
            "schedule_type":    s.schedule_type,
            "day_of_week":      s.day_of_week,
            "time_str":         s.time_str,
            "device_ids":       device_ids,
            "command_key":      s.command_key,
            "saved_command_id": s.saved_command_id,
            "save_path":        s.save_path,
            "is_active":        s.is_active,
            "created_at":       s.created_at.isoformat() if s.created_at else None,
        })
    return result


@router.post("/schedules", status_code=201)
async def create_schedule(
    schedule: BackupScheduleCreate,
    db: Session = Depends(get_db),
):
    """Yeni zamanlanmış görev oluşturur; APScheduler anında güncellenir."""
    # Haftalık için gün zorunlu
    if schedule.schedule_type == "weekly" and schedule.day_of_week is None:
        raise HTTPException(
            status_code=400,
            detail="Haftalık zamanlama için 'day_of_week' (0-6) zorunludur.",
        )

    # saved_command için ID zorunlu ve var olmalı
    if schedule.command_key == "saved_command":
        if not schedule.saved_command_id:
            raise HTTPException(
                status_code=400,
                detail="'saved_command' için saved_command_id zorunludur.",
            )
        if not db.query(SavedCommand).filter(
            SavedCommand.id == schedule.saved_command_id
        ).first():
            raise HTTPException(
                status_code=404,
                detail=f"saved_command_id={schedule.saved_command_id} bulunamadı.",
            )

    # Cihazların varlığını kontrol et
    for did in schedule.device_ids:
        if not db.query(Device).filter(Device.id == did).first():
            raise HTTPException(
                status_code=404,
                detail=f"device_id={did} bulunamadı.",
            )

    new_schedule = BackupSchedule(
        name             = schedule.name,
        schedule_type    = schedule.schedule_type,
        day_of_week      = schedule.day_of_week,
        time_str         = schedule.time_str,
        device_ids       = json.dumps(schedule.device_ids),
        command_key      = schedule.command_key,
        saved_command_id = schedule.saved_command_id,
        save_path        = schedule.save_path or "",
        is_active        = True,
        created_at       = datetime.datetime.utcnow(),
    )
    db.add(new_schedule)
    db.commit()
    db.refresh(new_schedule)

    # APScheduler'ı anında güncelle — yeni görev hemen devreye girer
    from app.core.scheduler import sync_schedules
    await sync_schedules()

    return {
        "id":               new_schedule.id,
        "name":             new_schedule.name,
        "schedule_type":    new_schedule.schedule_type,
        "day_of_week":      new_schedule.day_of_week,
        "time_str":         new_schedule.time_str,
        "device_ids":       schedule.device_ids,
        "command_key":      new_schedule.command_key,
        "saved_command_id": new_schedule.saved_command_id,
        "save_path":        new_schedule.save_path,
        "is_active":        new_schedule.is_active,
    }


@router.delete("/schedules/{schedule_id}")
async def delete_schedule(schedule_id: int, db: Session = Depends(get_db)):
    """Zamanlanmış görevi siler; APScheduler anında güncellenir."""
    sched = db.query(BackupSchedule).filter(BackupSchedule.id == schedule_id).first()
    if not sched:
        raise HTTPException(status_code=404, detail="Zamanlanmış görev bulunamadı.")
    db.delete(sched)
    db.commit()

    from app.core.scheduler import sync_schedules
    await sync_schedules()

    return {"success": True, "message": f"Zamanlanmış görev #{schedule_id} silindi."}


@router.patch("/schedules/{schedule_id}/toggle")
async def toggle_schedule(schedule_id: int, db: Session = Depends(get_db)):
    """Görevi aktif ↔ pasif olarak değiştirir; APScheduler anında senkronize edilir."""
    sched = db.query(BackupSchedule).filter(BackupSchedule.id == schedule_id).first()
    if not sched:
        raise HTTPException(status_code=404, detail="Zamanlanmış görev bulunamadı.")

    sched.is_active = not sched.is_active
    db.commit()

    from app.core.scheduler import sync_schedules
    await sync_schedules()

    status_label = "aktif" if sched.is_active else "pasif"
    return {
        "success":   True,
        "is_active": sched.is_active,
        "message":   f"Görev #{schedule_id} {status_label} duruma getirildi.",
    }