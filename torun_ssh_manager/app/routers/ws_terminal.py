"""
app/routers/ws_terminal.py
──────────────────────────
Torun Metal NOC — WebSocket SSH Terminali
"""

import asyncio
import datetime
import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Depends
from sqlalchemy.orm import Session

from app.core.ssh_engine import AsyncSSHEngine
from app.models.database import get_db
from app.models.schemas import Device, SessionLog

logger = logging.getLogger(__name__)

router = APIRouter()


@router.websocket("/ws/terminal/{device_id}")
async def terminal_endpoint(
    websocket: WebSocket,
    device_id: int,
    db: Session = Depends(get_db),
) -> None:
    """
    WebSocket SSH terminali.

    Özellikler:
    • send_command() ile async komut gönderimi
    • 5 dakika hareketsizlikte otomatik bağlantı kapatma
    • Tüm exception türleri yakalanır; finally bloğu HER koşulda çalışır
    • WebSocketDisconnect normal akış — hata değil
    """
    await websocket.accept()

    # Cihaz kaydını getir
    device_info = db.query(Device).filter(Device.id == device_id).first()
    if not device_info:
        await _safe_send(websocket, "Hata: Cihaz veritabanında bulunamadı.\r\n")
        await _safe_close(websocket)
        return

    await _safe_send(
        websocket,
        f"Cihaza bağlanılıyor: {device_info.ip_address} ...\r\n",
    )

    engine = AsyncSSHEngine(
        ip              = device_info.ip_address,
        username        = device_info.username or "",
        password        = device_info.encrypted_password or "",
        device_type     = device_info.device_type,
        auth_profile_id = device_info.auth_profile_id,
    )

    try:
        await engine.connect()

        # İlk prompt'u al
        prompt = await engine.send_command("\n")
        await _safe_send(websocket, f"Bağlantı Başarılı.\r\n{prompt}")

        # Komut döngüsü
        while True:
            try:
                command: str = await asyncio.wait_for(
                    websocket.receive_text(),
                    timeout=300,  # 5 dakika hareketsizlik
                )
            except asyncio.TimeoutError:
                await _safe_send(
                    websocket,
                    "\r\n[Hareketsizlik nedeniyle bağlantı kapatıldı — 5 dk]\r\n",
                )
                break

            if command.strip().lower() in {"exit", "quit"}:
                await _safe_send(websocket, "Bağlantı kapatılıyor...\r\n")
                break

            output: str = await engine.send_command(command)
            await _safe_send(websocket, output)

            if command.strip():
                _write_log(db, device_id, command.strip(), "Success")

    except WebSocketDisconnect:
        logger.info("WebSocket istemcisi bağlantıyı kesti (device_id=%s).", device_id)

    except Exception as exc:
        err_msg = str(exc)
        logger.error(
            "WebSocket terminal hatası (device_id=%s): %s",
            device_id, err_msg, exc_info=True,
        )
        await _safe_send(websocket, f"\r\nBağlantı Hatası: {err_msg}\r\n")
        _write_log(db, device_id, "[CONNECT/EXECUTE]", f"Error: {err_msg}")

    finally:
        engine.disconnect()
        await _safe_close(websocket)


# ── Yardımcılar ───────────────────────────────────────────────────────────────

async def _safe_send(websocket: WebSocket, text: str) -> None:
    try:
        await websocket.send_text(text)
    except Exception:
        pass


async def _safe_close(websocket: WebSocket) -> None:
    try:
        await websocket.close()
    except Exception:
        pass


def _write_log(db: Session, device_id: int, command: str, status: str) -> None:
    try:
        db.add(SessionLog(
            device_id        = device_id,
            command_executed = command,
            status           = status,
            timestamp        = datetime.datetime.utcnow(),
        ))
        db.commit()
    except Exception as exc:
        logger.warning("Log yazılamadı: %s", exc)
        db.rollback()