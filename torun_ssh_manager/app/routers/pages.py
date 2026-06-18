"""
app/routers/pages.py
────────────────────
Torun Metal NOC — HTML Sayfa Yönlendiricisi
"""

import configparser
import os

import shutil
import glob
from fastapi.responses import FileResponse

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.core.config import runtime_state
from app.models.database import get_db
from app.models.schemas import Device, SessionLog

router = APIRouter()

_base_dir   = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../"))
templates   = Jinja2Templates(directory=os.path.join(_base_dir, "templates"))


def _resp(request: Request, template: str, ctx: dict):
    ctx["request"]      = request
    ctx["current_user"] = request.cookies.get("session_user", "")
    return templates.TemplateResponse(request=request, name=template, context=ctx)


async def _check_auth(request: Request) -> bool:
    return bool(request.cookies.get("session_user"))


# ── Auth ──────────────────────────────────────────────────────────────────────

@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    return _resp(request, "login.html", {})


@router.post("/login")
async def do_login(
    request:  Request,
    username: str = Form(...),
    password: str = Form(...),
):
    cfg      = configparser.ConfigParser()
    cfg_path = str(runtime_state.config_file)
    if os.path.exists(cfg_path):
        cfg.read(cfg_path, encoding="utf-8")

    valid_user = cfg.get("WEB_ADMIN", "user", fallback="admin")
    valid_pass = cfg.get("WEB_ADMIN", "pass", fallback="admin123")

    if username == valid_user and password == valid_pass:
        response = RedirectResponse(url="/", status_code=303)
        response.set_cookie(
            key="session_user", value=username, httponly=True, max_age=86400
        )
        return response

    return _resp(request, "login.html", {"error": "Geçersiz kullanıcı adı veya şifre!"})


@router.get("/logout")
async def logout(request: Request):
    response = RedirectResponse(url="/login", status_code=303)
    response.delete_cookie("session_user")
    return response


# ── Sayfalar ──────────────────────────────────────────────────────────────────

@router.get("/", response_class=HTMLResponse)
async def dashboard(request: Request, db: Session = Depends(get_db)):
    if not await _check_auth(request):
        return RedirectResponse("/login", status_code=303)
    devices = db.query(Device).all()
    logs    = db.query(SessionLog).order_by(SessionLog.timestamp.desc()).limit(15).all()
    return _resp(request, "dashboard.html", {
        "devices":      devices,
        "logs":         logs,
        "device_count": len(devices),
        "cisco_count":  sum(1 for d in devices if d.device_type == "cisco_ios"),
        "hp_count":     sum(1 for d in devices if d.device_type == "hp_procurve"),
        "other_count":  sum(
            1 for d in devices if d.device_type not in ("cisco_ios", "hp_procurve")
        ),
    })


@router.get("/devices", response_class=HTMLResponse)
async def devices_page(request: Request, db: Session = Depends(get_db)):
    if not await _check_auth(request):
        return RedirectResponse("/login", status_code=303)
    devices = db.query(Device).order_by(Device.group_name, Device.name).all()
    groups  = sorted(set(d.group_name for d in devices if d.group_name))
    return _resp(request, "devices.html", {"devices": devices, "groups": groups})


@router.get("/terminal/{device_id}", response_class=HTMLResponse)
async def terminal_page(request: Request, device_id: int, db: Session = Depends(get_db)):
    if not await _check_auth(request):
        return RedirectResponse("/login", status_code=303)
    device = db.query(Device).filter(Device.id == device_id).first()
    if not device:
        return HTMLResponse(
            "<h1 style='color:white;font-family:sans-serif;padding:2rem'>Cihaz bulunamadı.</h1>",
            status_code=404,
        )
    return _resp(request, "terminal.html", {"device": device})


@router.get("/backup", response_class=HTMLResponse)
async def backup_page(request: Request, db: Session = Depends(get_db)):
    if not await _check_auth(request):
        return RedirectResponse("/login", status_code=303)
    devices = db.query(Device).order_by(Device.group_name, Device.name).all()
    groups  = sorted(set(d.group_name for d in devices if d.group_name))
    return _resp(request, "backup.html", {"devices": devices, "groups": groups})


@router.get("/mac-report", response_class=HTMLResponse)
async def mac_report_page(request: Request, db: Session = Depends(get_db)):
    if not await _check_auth(request):
        return RedirectResponse("/login", status_code=303)
    devices = db.query(Device).order_by(Device.group_name, Device.name).all()
    return _resp(request, "mac_report.html", {"devices": devices})


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request):
    if not await _check_auth(request):
        return RedirectResponse("/login", status_code=303)
    runtime_state.load_credentials()

    cfg      = configparser.ConfigParser()
    cfg_path = str(runtime_state.config_file)
    if os.path.exists(cfg_path):
        cfg.read(cfg_path, encoding="utf-8")

    web_user    = cfg.get("WEB_ADMIN", "user",        fallback="admin")
    backup_path = cfg.get("BACKUP",    "backup_path", fallback="").strip()
    default_backup_path = os.path.join(runtime_state.base_dir, "Backups")

    return _resp(request, "settings.html", {
        "global_user":         runtime_state.global_ssh_user,
        "has_password":        bool(runtime_state.global_ssh_pass),
        "web_user":            web_user,
        "backup_path":         backup_path,
        "default_backup_path": default_backup_path,
    })


@router.get("/download_all_backups")
async def download_all_backups(request: Request):
    if not await _check_auth(request):
        return RedirectResponse("/login", status_code=303)

    cfg = configparser.ConfigParser()
    cfg_path = str(runtime_state.config_file)
    if os.path.exists(cfg_path):
        cfg.read(cfg_path, encoding="utf-8")
        backup_dir = cfg.get("BACKUP", "backup_path", fallback="").strip()
    else:
        backup_dir = ""

    if not backup_dir:
        backup_dir = os.path.join(runtime_state.base_dir, "Backups")

    if not os.path.exists(backup_dir):
        return HTMLResponse("<h1 style='padding:2rem;font-family:sans-serif;color:white;background:#0a0a0a;height:100vh;'>Henüz alınmış bir yedek yok!</h1>", status_code=404)

    zip_path = os.path.join(runtime_state.base_dir, "NOC_Tum_Yedekler")
    shutil.make_archive(zip_path, 'zip', backup_dir)

    return FileResponse(
        path=f"{zip_path}.zip",
        filename="TorunMetal_Tum_Yedekler.zip",
        media_type='application/zip'
    )


@router.get("/download_latest_backup")
async def download_latest_backup(request: Request):
    if not await _check_auth(request):
        return RedirectResponse("/login", status_code=303)

    cfg = configparser.ConfigParser()
    cfg_path = str(runtime_state.config_file)
    if os.path.exists(cfg_path):
        cfg.read(cfg_path, encoding="utf-8")
        backup_dir = cfg.get("BACKUP", "backup_path", fallback="").strip()
    else:
        backup_dir = ""

    if not backup_dir:
        backup_dir = os.path.join(runtime_state.base_dir, "Backups")

    if not os.path.exists(backup_dir):
        return HTMLResponse("<h1 style='padding:2rem;font-family:sans-serif;color:white;background:#0a0a0a;height:100vh;'>Henüz alınmış bir yedek yok!</h1>", status_code=404)

    subfolders = [f.path for f in os.scandir(backup_dir) if f.is_dir()]
    
    if not subfolders:
        return HTMLResponse("<h1 style='padding:2rem;font-family:sans-serif;color:white;background:#0a0a0a;height:100vh;'>Yedek klasörü içi boş!</h1>", status_code=404)

    latest_folder = max(subfolders, key=os.path.getctime)
    folder_name = os.path.basename(latest_folder) # Örn: 2026-05-13

    zip_path = os.path.join(runtime_state.base_dir, f"NOC_Son_Yedek_{folder_name}")
    shutil.make_archive(zip_path, 'zip', latest_folder)

    return FileResponse(
        path=f"{zip_path}.zip",
        filename=f"TorunMetal_{folder_name}_Yedekleri.zip",
        media_type='application/zip'
    )