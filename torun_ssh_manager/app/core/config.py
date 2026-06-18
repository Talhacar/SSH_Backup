"""
app/core/config.py
──────────────────
Torun Metal NOC — Çalışma Zamanı Durumu ve Yapılandırma

RuntimeState singleton'ı:
  • config.ini okuma / yazma
  • Global SSH kimlik bilgilerini bellekte tutar
  • SSH timeout ayarını sağlar
"""

import base64
import configparser
import os


class RuntimeState:
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._init_state()
        return cls._instance

    def _init_state(self) -> None:
        self.global_ssh_user: str = ""
        self.global_ssh_pass: str = ""
        # Proje kök dizini: bu dosya app/core/config.py → iki üst dizin
        self.base_dir: str = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "../../")
        )
        self.config_file: str = os.path.join(self.base_dir, "config.ini")
        self.load_credentials()

    # ── Ayar okuma ────────────────────────────────────────────────────────────

    def get_timeout(self) -> int:
        cfg = configparser.ConfigParser()
        if os.path.exists(self.config_file):
            cfg.read(self.config_file, encoding="utf-8")
            return cfg.getint("NETWORK", "ssh_timeout", fallback=15)
        return 15

    def load_credentials(self) -> None:
        cfg = configparser.ConfigParser()
        if os.path.exists(self.config_file):
            cfg.read(self.config_file, encoding="utf-8")
            if cfg.has_section("CREDENTIALS"):
                self.global_ssh_user = cfg.get("CREDENTIALS", "user", fallback="")
                encoded = cfg.get("CREDENTIALS", "pass", fallback="")
                if encoded:
                    try:
                        self.global_ssh_pass = base64.b64decode(
                            encoded.encode("utf-8")
                        ).decode("utf-8")
                    except Exception:
                        self.global_ssh_pass = ""

    # ── Ayar yazma ────────────────────────────────────────────────────────────

    def save_credentials(self, user: str, password: str) -> None:
        self.global_ssh_user = user
        self.global_ssh_pass = password

        cfg = configparser.ConfigParser()
        if os.path.exists(self.config_file):
            cfg.read(self.config_file, encoding="utf-8")

        if not cfg.has_section("CREDENTIALS"):
            cfg.add_section("CREDENTIALS")

        cfg.set("CREDENTIALS", "user", user)
        if password:
            encoded = base64.b64encode(password.encode("utf-8")).decode("utf-8")
            cfg.set("CREDENTIALS", "pass", encoded)
        else:
            cfg.set("CREDENTIALS", "pass", "")

        with open(self.config_file, "w", encoding="utf-8") as f:
            cfg.write(f)


# Uygulama genelinde tek örnek
runtime_state = RuntimeState()