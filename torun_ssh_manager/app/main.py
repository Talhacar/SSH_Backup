"""
app/main.py
───────────
Torun Metal NOC — FastAPI Uygulama Giriş Noktası

Lifespan:
  startup  →  1. Veritabanı tabloları kontrol/oluştur (migration güvenli)
               2. APScheduler başlat
               3. Veritabanındaki aktif zamanlanmış görevleri yükle
  shutdown →  APScheduler düzgünce durdurulur
"""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.models.database import init_db
from app.routers import api, backup, pages, ws_terminal

# Temel loglama — uvicorn çalışırken konsola yansır
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # ── Startup ──────────────────────────────────────────────────────────────
    # 1. Veritabanı: tabloları oluştur / migration uygula — canlı veri korunur
    init_db()
    logger.info("Veritabanı hazır.")

    # 2. APScheduler başlat
    from app.core.scheduler import scheduler, sync_schedules
    scheduler.start()
    logger.info("APScheduler başlatıldı.")

    # 3. Mevcut aktif zamanlanmış görevleri yükle
    try:
        await sync_schedules()
        logger.info("Zamanlanmış görevler yüklendi.")
    except Exception as exc:
        # Zamanlayıcı yüklenmemesi uygulamanın başlamasını engellememeli
        logger.error(
            "sync_schedules başlangıçta hata verdi: %s", exc, exc_info=True
        )

    yield  # ← uygulama burada çalışır

    # ── Shutdown ──────────────────────────────────────────────────────────────
    scheduler.shutdown(wait=False)
    logger.info("APScheduler durduruldu.")


app = FastAPI(
    title="Torun Metal NOC Dashboard",
    description="Gelişmiş Ağ Yönetim ve Yedekleme Merkezi",
    version="3.1.0",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url=None,
)

app.include_router(pages.router)
app.include_router(api.router)
app.include_router(ws_terminal.router)
app.include_router(backup.router)