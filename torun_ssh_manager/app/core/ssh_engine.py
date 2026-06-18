"""
app/core/ssh_engine.py
======================
Torun Metal NOC — Async SSH Motoru
Paramiko 2.12.0 — Legacy KEX / RSA Uyumlu Sürüm

ÇÖZÜLEN SORUNLAR
────────────────
1. Eski HP ProCurve ve Cisco switch'lerde KEX anlaşması hatası:
     "Incompatible ssh peer (no acceptable kex algorithm)"
   ÇÖZÜM: requirements.txt içinde paramiko==2.12.0 sabitledi.
   Bu sürüm diffie-hellman-group1-sha1 / group14-sha1 gibi eski KEX
   algoritmalarını native destekler — MANUEL YAMA GEREKMİYOR.

2. RSA host-key anlaşmazlığı:
     "Incompatible ssh peer (no acceptable host key)"
   ÇÖZÜM: device_dict içinde disabled_algorithms ile rsa-sha2-256/512
   devre dışı bırakılır; Paramiko eski "ssh-rsa" (SHA-1)'a döner.

3. AsyncSSHEngine.connect() imzası backup.py ile tutarsızdı.
   ÇÖZÜM: __init__ artık auth_profile_id parametresini kabul eder ve
   AuthProfile tablosundan kimlik çözümler.

4. Ping bypass: ping başarısız olsa bile SSH denemeye devam edilir
   (bu dosyada değil, backup.py'da — engine sadece bağlanır).

KORUMA ALTI KURALLAR
────────────────────
• Global kimlik fallback  — config.ini Base64 kimlik desteği
• AuthProfile öncelik     — cihaza bağlı profil varsa önce o kullanılır
• ENABLE / SECRET         — HP '>' modunda kalması engellendi
• HP fast_cli = False     — terminal width / pagination hataları önlendi
• Timeout                 — config.ini NETWORK.ssh_timeout, fallback=15 s
• asyncio.to_thread       — HER senkron Netmiko çağrısı async sarılı
"""
from __future__ import annotations

import asyncio
import logging
from typing import Optional

from netmiko import ConnectHandler
from netmiko.exceptions import (
    AuthenticationException,
    NetmikoAuthenticationException,
    NetmikoTimeoutException,
)

from app.core.config import runtime_state

logger = logging.getLogger(__name__)


# ── Legacy SSH Uyum Ayarı ─────────────────────────────────────────────────────
# Paramiko 2.9+ sürümlerinde rsa-sha2-256 ve rsa-sha2-512 öncelikli.
# Eski switch'ler yalnızca "ssh-rsa" (SHA-1) desteklediği için anlaşma bozulur.
# Bu listeyi disabled_algorithms'e ekleyince Paramiko eski tipine geri döner.
# KEX için AYRI YAMA GEREKMİYOR — paramiko 2.12.0 group1/group14-sha1 native.
_LEGACY_DISABLED_ALGORITHMS: dict[str, list[str]] = {
    "pubkeys": ["rsa-sha2-256", "rsa-sha2-512"],
}


class AsyncSSHEngine:
    """
    Netmiko'yu FastAPI'nin async event loop'unu bloklamadan çalıştıran wrapper.

    Kimlik Çözümleme Hiyerarşisi:
      1. auth_profile_id  →  AuthProfile tablosundan username + password
      2. username / password  →  cihaza özel, doğrudan verilmiş
      3. config.ini CREDENTIALS  →  global fallback
    """

    def __init__(
        self,
        ip: str,
        username: str,
        password: str,
        device_type: str,
        auth_profile_id: Optional[int] = None,
    ) -> None:
        self.ip              = ip
        self.username        = username or ""
        self.password        = password or ""
        self.device_type     = device_type
        self.auth_profile_id = auth_profile_id
        self.connection: Optional[object] = None
        self.timeout: int    = runtime_state.get_timeout()  # fallback = 15 s

    # ── Özel Yardımcılar ──────────────────────────────────────────────────────

    def _resolve_credentials(self) -> tuple[str, str]:
        """
        Bağlantı için kullanılacak kullanıcı adı + şifreyi döndürür.
        AuthProfile → cihaza özel → global fallback sırasıyla dener.
        """
        # 1. AuthProfile tablosundan oku
        if self.auth_profile_id:
            try:
                from app.models.database import SessionLocal
                from app.models.schemas import AuthProfile
                db = SessionLocal()
                try:
                    prof = db.query(AuthProfile).filter(
                        AuthProfile.id == self.auth_profile_id
                    ).first()
                    if prof and prof.username:
                        return prof.username, prof.encrypted_password
                finally:
                    db.close()
            except Exception as exc:
                logger.warning("AuthProfile okunamadı (id=%s): %s", self.auth_profile_id, exc)

        # 2. Cihaza özel şifre
        if self.password:
            return self.username, self.password

        # 3. Global config.ini kimliği
        runtime_state.load_credentials()
        if runtime_state.global_ssh_pass:
            return runtime_state.global_ssh_user, runtime_state.global_ssh_pass

        raise RuntimeError(
            "Şifre eksik! Cihaza özel şifre, kimlik profili veya "
            "Ayarlar → Genel Ayarlar'dan Global SSH Şifresi tanımlayın."
        )

    def _build_device_dict(self, device_type: str, username: str, password: str) -> dict:
        """
        Netmiko ConnectHandler sözlüğü.
        Tüm bağlantı parametreleri + legacy SSH uyum ayarları tek yerde.
        """
        device: dict = {
            "device_type"         : device_type,
            "host"                : self.ip,
            "username"            : username,
            "password"            : password,
            "secret"              : password,  # HP Enable — '>' modunu kırar
            "timeout"             : self.timeout,
            "global_delay_factor" : 2,
            "session_timeout"     : 60,
            # ── Legacy SSH Uyumu ──────────────────────────────────────────────
            # paramiko==2.12.0 + disabled_algorithms birlikte:
            #   • KEX  : diffie-hellman-group1/14-sha1 NATIVE → ek yama yok
            #   • HOST : rsa-sha2-256/512 devre dışı → ssh-rsa (SHA-1) kullanılır
            "disabled_algorithms" : _LEGACY_DISABLED_ALGORITHMS,
        }

        # HP ProCurve — terminal genişliği / "Press any key" önlemi
        if device_type == "hp_procurve":
            device["fast_cli"] = False

        return device

    # ── Senkron Bağlantı (asyncio.to_thread içinde çalışır) ──────────────────

    def _sync_connect(self) -> object:
        username, password = self._resolve_credentials()

        netmiko_type: str = (
            self.device_type
            if self.device_type and self.device_type != "autodetect"
            else "cisco_ios"
        )

        device = self._build_device_dict(netmiko_type, username, password)
        connection: Optional[object] = None

        try:
            connection = ConnectHandler(**device)

            # HP / Cisco — cihaz '>' (user exec) modundaysa enable moduna geç
            if not connection.check_enable_mode():
                connection.enable()

            return connection

        except (AuthenticationException, NetmikoAuthenticationException) as exc:
            # HP ProCurve — bazı modeller boş kullanıcı adıyla bağlanabiliyor
            if netmiko_type == "hp_procurve":
                logger.debug(
                    "HP ProCurve %s: normal kimlik reddedildi, boş username deneniyor…",
                    self.ip,
                )
                try:
                    device["username"] = ""
                    connection = ConnectHandler(**device)
                    if not connection.check_enable_mode():
                        connection.enable()
                    return connection
                except Exception:
                    pass  # ikinci deneme de başarısız → aşağıdaki raise'e düş

            raise RuntimeError(
                "Şifre/Yetki Hatası: SSH kimlik doğrulaması reddedildi. "
                "Kullanıcı adı ve şifreyi kontrol edin."
            ) from exc

        except NetmikoTimeoutException as exc:
            raise RuntimeError(
                f"Zaman Aşımı: {self.ip} cihazı {self.timeout} saniye içinde yanıt vermedi."
            ) from exc

        except Exception as exc:
            raise RuntimeError(f"Bağlantı Kurulamadı: {exc}") from exc

    def _sync_send_command(self, command: str) -> str:
        if not self.connection:
            raise RuntimeError("Bağlantı mevcut değil.")
        return self.connection.send_command_timing(
            command,
            delay_factor=2,
            strip_prompt=True,
            strip_command=True,
        )

    def _sync_send_config(self, commands: list[str]) -> str:
        """Config modu komut seti için toplu gönderim (Cisco + HP)."""
        if not self.connection:
            raise RuntimeError("Bağlantı mevcut değil.")
        return self.connection.send_config_set(commands, delay_factor=2)

    def _sync_disconnect(self) -> None:
        if self.connection:
            try:
                self.connection.disconnect()
            except Exception:
                pass
            finally:
                self.connection = None

    # ── Async Genel API ───────────────────────────────────────────────────────

    async def connect(self) -> None:
        """SSH bağlantısını thread-pool'da açar, event loop'u bloklamaz."""
        self.connection = await asyncio.to_thread(self._sync_connect)

    async def send_command(self, command: str) -> str:
        """Tek satır komut gönderir; ws_terminal.py tarafından kullanılır."""
        return await asyncio.to_thread(self._sync_send_command, command)

    async def send_config(self, commands: list[str]) -> str:
        """Config modu komut seti gönderir."""
        return await asyncio.to_thread(self._sync_send_config, commands)

    async def send_config_set(self, commands: list[str]) -> str:
        """backup.py uyumluluğu için alias — send_config ile aynı davranış."""
        return await asyncio.to_thread(self._sync_send_config, commands)

    def disconnect(self) -> None:
        """Senkron kapatma; ws_terminal.py finally bloğundan çağrılır."""
        self._sync_disconnect()