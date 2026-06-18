"""
app/core/scheduler.py
─────────────────────
Torun Metal NOC — APScheduler Motoru

Sorumluluklar:
  1. AsyncIOScheduler tek örneğini yönetir.
  2. Veritabanındaki aktif BackupSchedule kayıtlarını okuyup
     CronTrigger ile zamanlayıcıya ekler / günceller / kaldırır.
  3. Zamanı gelince _run_scheduled_backup() → backup.py::_run_backup_job()
     zincirini başlatır.

Kullanım:
  from app.core.scheduler import scheduler, sync_schedules
  scheduler.start()
  await sync_schedules()
"""

import json
import logging
import uuid
from typing import List

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

logger = logging.getLogger(__name__)

# Uygulama genelinde tek scheduler örneği
scheduler = AsyncIOScheduler(timezone="Europe/Istanbul")


async def _run_scheduled_backup(
    schedule_id: int,
    device_ids: List[int],
    command_key: str,
    save_path: str,
    saved_command_id,
) -> None:
    """
    APScheduler bu fonksiyonu zamanı gelince çağırır.
    backup.py::_run_backup_job'u doğrudan asyncio görevi olarak başlatır.
    ACTIVE_JOBS sözlüğüne kayıt yapılır; durum izlenebilir olur.
    """
    # Geç import — başlangıçta döngüsel bağımlılığı önler
    from app.routers.backup import _run_backup_job, ACTIVE_JOBS

    job_id = f"sched-{schedule_id}-{uuid.uuid4().hex[:8]}"
    ACTIVE_JOBS[job_id] = {
        "status":         "running",
        "total":          len(device_ids),
        "completed":      0,
        "current_device": "",
        "results":        [],
        "cancelled":      False,
        "error":          "",
        "scheduled":      True,         # zamanlayıcıdan geldiğini işaretler
        "schedule_id":    schedule_id,
    }

    logger.info(
        "Zamanlanmış yedekleme başlatıldı — schedule_id=%s  job_id=%s  "
        "device_ids=%s  command=%s",
        schedule_id, job_id, device_ids, command_key,
    )

    try:
        await _run_backup_job(
            job_id=job_id,
            device_ids=device_ids,
            command_key=command_key,
            custom_command="",          # zamanlanmış görevlerde kullanılmaz
            save_path=save_path,
            saved_command_id=saved_command_id,
        )
    except Exception as exc:
        logger.error(
            "Zamanlanmış yedekleme HATA — schedule_id=%s  job_id=%s  hata=%s",
            schedule_id, job_id, exc, exc_info=True,
        )
        ACTIVE_JOBS[job_id]["status"] = "error"
        ACTIVE_JOBS[job_id]["error"]  = str(exc)


async def sync_schedules() -> None:
    """
    Veritabanındaki aktif BackupSchedule kayıtlarını okur ve
    APScheduler'ı buna göre senkronize eder:

      • Yeni eklenen kayıtlar      →  scheduler'a eklenir
      • Silinen / pasife alınanlar →  scheduler'dan kaldırılır
      • Mevcut ve değişmemişler    →  güncellenir (remove + add)

    Her POST/DELETE/PATCH /api/schedules çağrısından sonra tetiklenir.
    """
    # Geç import — döngüsel bağımlılığı önler
    from app.models.database import SessionLocal
    from app.models.schemas import BackupSchedule

    db = SessionLocal()
    try:
        active_schedules = (
            db.query(BackupSchedule)
            .filter(BackupSchedule.is_active.is_(True))
            .all()
        )
    finally:
        db.close()

    # Zamanlayıcıda hâlihazırda kayıtlı iş ID'leri
    existing_job_ids = {job.id for job in scheduler.get_jobs()}
    wanted_job_ids: set[str] = set()

    for schedule in active_schedules:
        job_id = f"backup_schedule_{schedule.id}"
        wanted_job_ids.add(job_id)

        # time_str → saat:dakika ayrıştır ('HH:MM')
        try:
            hour_str, minute_str = schedule.time_str.strip().split(":")
            hour   = int(hour_str)
            minute = int(minute_str)
        except (ValueError, AttributeError):
            logger.warning(
                "BackupSchedule id=%s geçersiz time_str: '%s' — atlandı.",
                schedule.id, schedule.time_str,
            )
            continue

        # CronTrigger oluştur
        if schedule.schedule_type == "weekly":
            dow = schedule.day_of_week if schedule.day_of_week is not None else 0
            trigger = CronTrigger(
                day_of_week=dow,
                hour=hour,
                minute=minute,
                timezone="Europe/Istanbul",
            )
        else:  # daily
            trigger = CronTrigger(
                hour=hour,
                minute=minute,
                timezone="Europe/Istanbul",
            )

        # device_ids JSON string → liste
        try:
            device_ids: List[int] = json.loads(schedule.device_ids or "[]")
        except (json.JSONDecodeError, TypeError):
            device_ids = []

        if not device_ids:
            logger.warning(
                "BackupSchedule id=%s device_ids boş — atlandı.", schedule.id
            )
            continue

        # Zaten varsa güncelle (sil + ekle), yoksa doğrudan ekle
        if job_id in existing_job_ids:
            scheduler.remove_job(job_id)
            logger.debug("Zamanlayıcı görevi güncelleniyor: %s", job_id)

        scheduler.add_job(
            _run_scheduled_backup,
            trigger=trigger,
            id=job_id,
            kwargs={
                "schedule_id":      schedule.id,
                "device_ids":       device_ids,
                "command_key":      schedule.command_key,
                "save_path":        schedule.save_path or "",
                "saved_command_id": schedule.saved_command_id,
            },
            replace_existing=True,
            misfire_grace_time=300,   # 5 dakikaya kadar kaçırılan görevler çalışır
            coalesce=True,            # aynı görevin birden fazla kopyası birikmez
        )
        logger.info(
            "Zamanlayıcıya eklendi: %s (%s %02d:%02d device_ids=%s command=%s)",
            job_id, schedule.schedule_type,
            hour, minute, device_ids, schedule.command_key,
        )

    # Artık aktif olmayan / silinmiş görevleri kaldır
    orphan_ids = existing_job_ids - wanted_job_ids
    for orphan_id in orphan_ids:
        # Yalnızca kendi convention'ımıza ait job'ları kaldır
        if orphan_id.startswith("backup_schedule_"):
            scheduler.remove_job(orphan_id)
            logger.info("Zamanlayıcıdan kaldırıldı (artık aktif değil): %s", orphan_id)