"""
app/routers/backup.py
─────────────────────
Torun Metal NOC — Akıllı Yedekleme Motoru

Düzeltmeler v3.1:
  1. PING BYPASS: ping başarısız olsa bile SSH denemeye devam edilir.
     Bazı ortamlarda ICMP yetkisi olmadığı için ping her zaman başarısız
     dönebilir. Artık ping = öneri niteliğinde; bağlantı yine denenir.
  2. full_config komutu COMMAND_MAP'e eklendi.
  3. AsyncSSHEngine auth_profile_id parametresini doğru alıyor.
"""
from __future__ import annotations

import asyncio
import configparser
import os
import re
import sys
import time
import traceback
import shutil
import uuid
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.config import runtime_state
from app.core.ssh_engine import AsyncSSHEngine
from app.models.database import SessionLocal, get_db
from app.models.schemas import Device, SavedCommand, SessionLog

router = APIRouter(prefix="/api")

# Çalışan / tamamlanan işlerin durumu
ACTIVE_JOBS: dict[str, dict] = {}


# ── Komut Haritası ────────────────────────────────────────────────────────────

COMMAND_MAP: dict[str, dict[str, str]] = {
    "running_config": {
        "cisco_ios":   "show running-config",
        "hp_procurve": "show running-config",
        "default":     "show running-config",
    },
    "full_config": {
        "cisco_ios":   "show running-config full",
        "hp_procurve": "show full-configuration",
        "default":     "show full-configuration",
    },
    "port_status": {
        "cisco_ios":   "show interfaces status",
        "hp_procurve": "show interfaces brief",
        "default":     "show interfaces status",
    },
    "mac_table": {
        "cisco_ios":   "show mac address-table",
        "hp_procurve": "show mac-address",
        "default":     "show mac",
    },
    "arp": {
        "cisco_ios":   "show arp",
        "hp_procurve": "show arp",
        "default":     "show arp",
    },
}


def _resolve_command(key: str, device_type: str) -> str:
    grp = COMMAND_MAP.get(key)
    if not grp:
        return key  # key bilinmiyorsa doğrudan komut olarak dene
    return grp.get(device_type, grp.get("default", key))


def _resolve_backup_dir(custom_path: str = "") -> str:
    if custom_path and custom_path.strip():
        return custom_path.strip()
    cfg = configparser.ConfigParser()
    cfg_path = str(runtime_state.config_file)
    if os.path.exists(cfg_path):
        cfg.read(cfg_path, encoding="utf-8")
        p = cfg.get("BACKUP", "backup_path", fallback="").strip()
        if p:
            return p
    return os.path.join(runtime_state.base_dir, "Backups")


# ── Request Şemaları ──────────────────────────────────────────────────────────

class BackupRequest(BaseModel):
    device_ids:       List[int]
    command_key:      str
    custom_command:   Optional[str] = ""
    save_path:        Optional[str] = ""
    saved_command_id: Optional[int] = None


# ── Ping (opsiyonel — başarısız olsa SSH yine denenir) ────────────────────────

async def _ping(ip: str, timeout: int = 2) -> bool:
    """
    ICMP ping dener. Herhangi bir nedenle başarısız olursa False döner.
    Bu fonksiyon sadece HIZLI erişilebilirlik kontrolü içindir;
    False dönse bile SSH denemesi DEVAM EDER.
    """
    if sys.platform == "win32":
        cmd = ["ping", "-n", "1", "-w", str(timeout * 1000), ip]
    else:
        cmd = ["ping", "-c", "1", "-W", str(timeout), ip]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(proc.wait(), timeout=timeout + 2)
        return proc.returncode == 0
    except Exception:
        return False


# ── HP ProCurve özel okuma yardımcıları ──────────────────────────────────────

def _hp_channel_init(conn) -> None:
    """HP splash ekranını / More prompt'unu temizler."""
    conn.write_channel("\n")
    time.sleep(1.0)
    conn.write_channel("no page\n")
    time.sleep(1.5)
    conn.read_channel()


def _hp_read_until_prompt(conn, command: str, timeout: int = 120) -> str:
    """HP kanalından prompt görünene kadar okur; More prompt'larını atlar."""
    conn.write_channel(command + "\n")
    output = ""
    start_time = time.time()
    prompt = conn.base_prompt if conn.base_prompt else ""

    while True:
        if time.time() - start_time > timeout:
            output += (
                f"\n\n[SİSTEM UYARISI: HP {timeout} saniye ZAMAN AŞIMI!]\n"
                f"--- SON OKUNAN ÇIKTI ---\n{output[-500:]}\n"
                f"--- BEKLENEN PROMPT: '{prompt}' ---"
            )
            break

        time.sleep(0.5)
        chunk = conn.read_channel()

        if chunk:
            output += chunk
            chunk_lower = chunk.lower()

            if (
                "-- more --" in chunk_lower
                or "press any key" in chunk_lower
                or "more" in chunk_lower
            ):
                conn.write_channel(" ")
                continue

            if prompt and prompt in chunk:
                break
            elif not prompt and (
                output.rstrip().endswith("#") or output.rstrip().endswith(">")
            ):
                break

    return output


# ── Senkron komut yardımcıları (asyncio.to_thread içinde çalışır) ─────────────

def _sync_connect(engine: AsyncSSHEngine) -> None:
    engine.connection = engine._sync_connect()


def _sync_disconnect(engine: AsyncSSHEngine) -> None:
    engine._sync_disconnect()


def _sync_run_standard(conn, command: str) -> str:
    return conn.send_command_timing(
        command, delay_factor=2, strip_prompt=True, strip_command=True,
    )


def _sync_run_hp(conn, command: str) -> str:
    _hp_channel_init(conn)
    return _hp_read_until_prompt(conn, command)


def _sync_run_multi(conn, commands: List[str], device_type: str) -> str:
    if device_type == "hp_procurve":
        _hp_channel_init(conn)
        return _hp_read_until_prompt(conn, "\n".join(commands))
    else:
        df = 2
        if len(commands) == 1:
            return conn.send_command_timing(
                commands[0], delay_factor=df, strip_prompt=True, strip_command=True,
            )
        return conn.send_config_set(commands, delay_factor=df)


# ── Async yardımcılar ─────────────────────────────────────────────────────────

async def _async_connect(engine: AsyncSSHEngine) -> None:
    await asyncio.to_thread(_sync_connect, engine)


async def _async_disconnect(engine: AsyncSSHEngine) -> None:
    await asyncio.to_thread(_sync_disconnect, engine)


async def _async_run_command(engine: AsyncSSHEngine, command: str, device_type: str) -> str:
    conn = engine.connection
    if device_type == "hp_procurve":
        return await asyncio.to_thread(_sync_run_hp, conn, command)
    return await asyncio.to_thread(_sync_run_standard, conn, command)


async def _async_run_custom(
    engine: AsyncSSHEngine, raw: str, device_type: str
) -> tuple[str, str]:
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    if not lines:
        lines = ["show version"]
    summary = " | ".join(lines) if len(lines) <= 3 else f"{lines[0]} … (+{len(lines)-1} komut)"
    output  = await asyncio.to_thread(_sync_run_multi, engine.connection, lines, device_type)
    return summary, output


# ── Hata sınıflandırıcı ───────────────────────────────────────────────────────

def _classify_error(exc: Exception) -> tuple[str, str]:
    msg        = str(exc).lower()
    full_trace = traceback.format_exc()

    if any(k in msg for k in ("authentication", "auth failed", "login failed", "permission denied")):
        return ("Şifre Hatası", f"SSH Kimlik Doğrulama Reddedildi!\n\nHATA DETAYI:\n{full_trace}")

    if any(k in msg for k in ("timeout", "timed out", "read timeout", "unreachable")):
        return ("Zaman Aşımı", f"Cihaz Yanıt Vermedi!\n\nHATA DETAYI:\n{full_trace}")

    return ("Bağlantı Hatası", f"Beklenmeyen Hata:\n\nHATA DETAYI:\n{full_trace}")


# ── Dosya yolu ────────────────────────────────────────────────────────────────

def _build_filepath(device_name: str, command_key: str, save_path: str) -> str:
    date_str   = datetime.now().strftime("%Y-%m-%d")
    backup_dir = os.path.join(_resolve_backup_dir(save_path), date_str)
    os.makedirs(backup_dir, exist_ok=True)
    safe_name = re.sub(r'[\\/:*?"<>|]', "-", device_name).replace(" ", "_")
    safe_cmd  = re.sub(r'[\\/:*?"<>| ]', "_", command_key)
    return os.path.join(backup_dir, f"{safe_name}_{safe_cmd}.txt")


# ── Ana yedekleme döngüsü ─────────────────────────────────────────────────────

async def _run_backup_job(
    job_id: str,
    device_ids: List[int],
    command_key: str,
    custom_command: str,
    save_path: str,
    saved_command_id: Optional[int],
) -> None:
    """
    Arka planda çalışan yedekleme döngüsü.

    PING BYPASS MANTIĞI:
    Ping başarısız olsa bile SSH bağlantısı denenir.
    Sadece ping'in de SSH'ın da başarısız olduğu durumda hata raporlanır.
    Bu sayede ICMP yetkisi olmayan ortamlarda (şirket ağları, VPN, vb.)
    yedekleme çalışmaya devam eder.
    """
    job = ACTIVE_JOBS[job_id]
    db: Session = SessionLocal()

    saved_cmd_text: Optional[str] = None
    if saved_command_id:
        sc = db.query(SavedCommand).filter(SavedCommand.id == saved_command_id).first()
        if sc:
            saved_cmd_text = sc.command_text

    try:
        for device_id in device_ids:
            if job["cancelled"]:
                job["status"] = "cancelled"
                break

            device = db.query(Device).filter(Device.id == device_id).first()
            if not device:
                job["completed"] += 1
                continue

            job["current_device"] = device.name

            # ── PING (opsiyonel, sadece bilgi amaçlı) ────────────────────────
            ping_ok = await _ping(device.ip_address)
            ping_note = "" if ping_ok else " [Ping yanıt vermedi, SSH deneniyor]"

            # ── SSH Bağlantısı ────────────────────────────────────────────────
            engine = AsyncSSHEngine(
                ip             = device.ip_address,
                username       = device.username or "",
                password       = device.encrypted_password or "",
                device_type    = device.device_type,
                auth_profile_id= device.auth_profile_id,
            )

            cmd_label = command_key
            output    = ""
            status    = "Başarılı"

            try:
                await _async_connect(engine)

                if command_key == "saved_command" and saved_cmd_text:
                    cmd_label, output = await _async_run_custom(
                        engine, saved_cmd_text, device.device_type
                    )
                elif command_key == "custom":
                    cmd_label, output = await _async_run_custom(
                        engine, custom_command or "show version", device.device_type
                    )
                else:
                    resolved  = _resolve_command(command_key, device.device_type)
                    cmd_label = resolved
                    output    = await _async_run_command(engine, resolved, device.device_type)

                # Dosyaya kaydet
                try:
                    fp = _build_filepath(device.name, command_key, save_path)
                    header = (
                        f"# Torun Metal NOC\n"
                        f"# Cihaz : {device.name}\n"
                        f"# IP    : {device.ip_address}\n"
                        f"# Komut : {cmd_label}\n"
                        f"# Tarih : {datetime.now().strftime('%d.%m.%Y %H:%M:%S')}\n"
                        f"# {'=' * 60}\n\n"
                    )
                    with open(fp, "w", encoding="utf-8") as f:
                        f.write(header + output)
                except Exception as fe:
                    output += f"\n\n[UYARI: Dosyaya kaydedilemedi → {fe}]"

                if ping_note:
                    output = ping_note.strip() + "\n\n" + output

            except Exception as exc:
                status, output = _classify_error(exc)
                if ping_note:
                    output = ping_note.strip() + "\n\n" + output

            finally:
                try:
                    await _async_disconnect(engine)
                except Exception:
                    pass

            _write_log(db, device_id, cmd_label, status)
            job["results"].append({
                "device_id":    device_id,
                "device_name":  device.name,
                "ip_address":   device.ip_address,
                "command_used": cmd_label,
                "status":       status,
                "output":       output,
            })
            job["completed"] += 1

        if not job["cancelled"]:
            job["status"] = "done"

    except Exception as exc:
        job["status"] = "error"
        job["error"]  = str(exc)
    finally:
        db.close()
        job["current_device"] = ""


def _write_log(db: Session, device_id: int, command: str, status: str) -> None:
    try:
        db.add(SessionLog(
            device_id        = device_id,
            command_executed = command,
            status           = status,
            timestamp        = datetime.utcnow(),
        ))
        db.commit()
    except Exception:
        db.rollback()


# ══════════════════════════════════════════════════════════════════════════════
# API Uç Noktaları
# ══════════════════════════════════════════════════════════════════════════════

@router.post("/backup/run")
async def run_backup(req: BackupRequest, background_tasks: BackgroundTasks):
    job_id = str(uuid.uuid4())
    ACTIVE_JOBS[job_id] = {
        "status":         "running",
        "total":          len(req.device_ids),
        "completed":      0,
        "current_device": "",
        "results":        [],
        "cancelled":      False,
        "error":          "",
    }
    background_tasks.add_task(
        _run_backup_job,
        job_id,
        req.device_ids,
        req.command_key,
        req.custom_command or "",
        req.save_path or "",
        req.saved_command_id,
    )
    return {"job_id": job_id}


@router.get("/backup/status/{job_id}")
async def backup_status(job_id: str):
    job = ACTIVE_JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="İş bulunamadı.")
    pct = int(job["completed"] / job["total"] * 100) if job["total"] > 0 else 0
    return {
        "status":         job["status"],
        "total":          job["total"],
        "completed":      job["completed"],
        "current_device": job["current_device"],
        "results":        job["results"],
        "progress":       pct,
        "error":          job.get("error", ""),
    }


@router.post("/backup/cancel/{job_id}")
async def cancel_backup(job_id: str):
    job = ACTIVE_JOBS.get(job_id)
    if job:
        job["cancelled"] = True
        job["status"]    = "cancelled"
    return {"success": True}


@router.get("/mac-report/{device_id}")
async def mac_report(device_id: int, db: Session = Depends(get_db)):
    device = db.query(Device).filter(Device.id == device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Cihaz bulunamadı.")

    cmd = _resolve_command("mac_table", device.device_type)
    engine = AsyncSSHEngine(
        ip              = device.ip_address,
        username        = device.username or "",
        password        = device.encrypted_password or "",
        device_type     = device.device_type,
        auth_profile_id = device.auth_profile_id,
    )
    try:
        await _async_connect(engine)
        raw = await _async_run_command(engine, cmd, device.device_type)
    except Exception as exc:
        label, detail = _classify_error(exc)
        raise HTTPException(status_code=503, detail=f"{label}: {detail}")
    finally:
        try:
            await _async_disconnect(engine)
        except Exception:
            pass

    entries = _parse_mac_table(raw, device.device_type)
    _write_log(db, device_id, cmd, "Başarılı")
    return {"raw": raw, "entries": entries}


def _parse_mac_table(output: str, device_type: str) -> list[dict]:
    entries = []
    if device_type == "cisco_ios":
        for m in re.finditer(
            r"^\s*(\d+)\s+([\da-fA-F]{4}\.[\da-fA-F]{4}\.[\da-fA-F]{4})\s+(\S+)\s+(\S+)",
            output, re.MULTILINE,
        ):
            entries.append({
                "vlan": m.group(1),
                "mac":  m.group(2).upper(),
                "type": m.group(3),
                "port": m.group(4),
            })
    elif device_type == "hp_procurve":
        for m in re.finditer(
            r"^\s*(\d+)\s+([\da-fA-F]{2}-[\da-fA-F]{2}-[\da-fA-F]{2}-"
            r"[\da-fA-F]{2}-[\da-fA-F]{2}-[\da-fA-F]{2})\s+(\S+)\s+(\S+)\s+(\S+)",
            output, re.MULTILINE,
        ):
            entries.append({
                "vlan": m.group(1),
                "mac":  m.group(2).replace("-", ":").upper(),
                "type": m.group(5),
                "port": m.group(4),
            })
    else:
        for m in re.finditer(r"([\da-fA-F]{2}[:\-]){5}[\da-fA-F]{2}", output, re.MULTILINE):
            entries.append({"vlan": "-", "mac": m.group(0).upper(), "type": "-", "port": "-"})
    return entries


@router.get("/download_all_backups")
async def download_all_backups():
    backup_folder = "Backups" 
    
    if not os.path.exists(backup_folder):
        return {"error": "Henüz alınmış bir yedek yok!"}

    zip_path = "NOC_Yedekler"
    shutil.make_archive(zip_path, 'zip', backup_folder)
    
    return FileResponse(
        path=f"{zip_path}.zip", 
        filename="TorunMetal_Yedekler.zip", 
        media_type='application/zip'
    )


@router.get("/download_latest_backup")
async def download_latest_backup():
    backup_folder = "Backups" 
    
    if not os.path.exists(backup_folder):
        return {"error": "Henüz alınmış bir yedek yok!"}
        
    files = [os.path.join(backup_folder, f) for f in os.listdir(backup_folder) if os.path.isfile(os.path.join(backup_folder, f))]
    
    if not files:
        return {"error": "Klasör içi boş, yedek yok!"}
        
    latest_file = max(files, key=os.path.getctime)
    filename = os.path.basename(latest_file)
    
    return FileResponse(
        path=latest_file, 
        filename=filename, 
        media_type='text/plain' 
    )