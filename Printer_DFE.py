"""
checker_dfe.py
Monitor de versão do Conector SAP – Thomson Reuters DFE
Execução: python checker_dfe.py
Agendamento: cron / Task Scheduler (veja README no final do arquivo)
"""

import os
import re
import time
import logging
import smtplib
import configparser
from pathlib import Path
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from dataclasses import dataclass, field
from typing import Optional

from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import (
    TimeoutException,
    NoSuchElementException,
    WebDriverException,
)

try:
    from webdriver_manager.chrome import ChromeDriverManager
    USE_WDM = True
except ImportError:
    USE_WDM = False

# ─────────────────────────────────────────────
# Configuração de logging
# ─────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("checker_dfe.log", encoding="utf-8"),
    ],
)
log = logging.getLogger(__name__)

# ─────────────────────────────────────────────
# Constantes
# ─────────────────────────────────────────────
TARGET_URL = "https://suporte.thomsonreuters.com.br/hc/pt-br/articles/360053215551-Mastersaf-DFe"
LOGIN_URL  = "https://suporte.thomsonreuters.com.br/hc/pt-br/signin"
VERSION_FILE = Path("versao.txt")
CONFIG_FILE  = Path("config.ini")

# Padrão: "Versão: 3.154.0 - 07/04/2026"  (ou variações com espaço/hífen)
VERSION_PATTERN = re.compile(
    r"Vers[aã]o[:\s]+v?(\d+\.\d+[\.\d]*)\s*[-–]\s*(\d{2}/\d{2}/\d{2,4})",
    re.IGNORECASE,
)


# ─────────────────────────────────────────────
# Dataclasses
# ─────────────────────────────────────────────
@dataclass
class AppConfig:
    username: str
    password: str
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_pass: str
    email_from: str
    email_to: list[str]
    headless: bool = True
    page_timeout: int = 30
    implicit_wait: int = 10

    @classmethod
    def from_file(cls, path: Path) -> "AppConfig":
        cfg = configparser.ConfigParser()
        cfg.read(path, encoding="utf-8")

        return cls(
            username     = cfg["auth"]["username"],
            password     = cfg["auth"]["password"],
            smtp_host    = cfg["smtp"]["host"],
            smtp_port    = cfg.getint("smtp", "port"),
            smtp_user    = cfg["smtp"]["user"],
            smtp_pass    = cfg["smtp"]["password"],
            email_from   = cfg["smtp"]["from"],
            email_to     = [e.strip() for e in cfg["smtp"]["to"].split(",")],
            headless     = cfg.getboolean("browser", "headless", fallback=True),
            page_timeout = cfg.getint("browser", "page_timeout", fallback=30),
            implicit_wait= cfg.getint("browser", "implicit_wait", fallback=10),
        )


@dataclass
class VersionInfo:
    version: str
    date: str

    def __str__(self) -> str:
        return f"Versão: {self.version} - {self.date}"

    def __eq__(self, other) -> bool:
        if not isinstance(other, VersionInfo):
            return False
        return self.version == other.version


# ─────────────────────────────────────────────
# Gerenciador do WebDriver
# ─────────────────────────────────────────────
class BrowserManager:
    def __init__(self, config: AppConfig):
        self.config = config
        self.driver: Optional[webdriver.Chrome] = None

    def __enter__(self) -> webdriver.Chrome:
        self.driver = self._build_driver()
        return self.driver

    def __exit__(self, *_):
        if self.driver:
            try:
                self.driver.quit()
                log.info("Navegador encerrado.")
            except Exception:
                pass

    def _build_driver(self) -> webdriver.Chrome:
        opts = Options()
        if self.config.headless:
            opts.add_argument("--headless=new")
        opts.add_argument("--no-sandbox")
        opts.add_argument("--disable-dev-shm-usage")
        opts.add_argument("--disable-gpu")
        opts.add_argument("--window-size=1920,1080")
        opts.add_argument(
            "user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        )
        if USE_WDM:
            service = Service(ChromeDriverManager().install())
        else:
            # Sem webdriver-manager: usa chromedriver do PATH
            service = Service()
        driver = webdriver.Chrome(service=service, options=opts)
        driver.implicitly_wait(self.config.implicit_wait)
        driver.set_page_load_timeout(self.config.page_timeout)
        log.info("Navegador iniciado (headless=%s).", self.config.headless)
        return driver


# ─────────────────────────────────────────────
# Serviço de autenticação
# ─────────────────────────────────────────────
class AuthService:
    def __init__(self, driver: webdriver.Chrome, config: AppConfig):
        self.driver = driver
        self.config = config
        self.wait = WebDriverWait(driver, config.page_timeout)

    def is_logged_in(self) -> bool:
        """Verifica se já há sessão ativa."""
        try:
            self.driver.find_element(By.CSS_SELECTOR, "a[href*='signout'], .user-avatar")
            return True
        except NoSuchElementException:
            return False

    def login(self) -> None:
        log.info("Acessando página de login: %s", LOGIN_URL)
        self.driver.get(LOGIN_URL)
        time.sleep(2)

        try:
            # Campo e-mail / usuário
            email_field = self.wait.until(
                EC.presence_of_element_located(
                    (By.CSS_SELECTOR, "input[name='user[email]'], input[type='email'], #user_email")
                )
            )
            email_field.clear()
            email_field.send_keys(self.config.username)

            # Campo senha
            pass_field = self.driver.find_element(
                By.CSS_SELECTOR, "input[name='user[password]'], input[type='password'], #user_password"
            )
            pass_field.clear()
            pass_field.send_keys(self.config.password)

            # Botão submit
            submit_btn = self.driver.find_element(
                By.CSS_SELECTOR,
                "input[type='submit'], button[type='submit'], .sign-in-btn",
            )
            submit_btn.click()

            # Aguarda redirecionamento pós-login
            self.wait.until(
                EC.any_of(
                    EC.url_contains("/hc/pt-br"),
                    EC.presence_of_element_located((By.CSS_SELECTOR, "a[href*='signout']")),
                )
            )
            log.info("Login efetuado com sucesso.")
        except TimeoutException as exc:
            raise RuntimeError("Timeout durante o login. Verifique credenciais ou seletores CSS.") from exc


# ─────────────────────────────────────────────
# Extrator de versão
# ─────────────────────────────────────────────
class VersionExtractor:
    SECTION_KEYWORDS = ["mastersaf dfe", "dfe mastersaf"]

    def __init__(self, driver: webdriver.Chrome, config: AppConfig):
        self.driver = driver
        self.config = config
        self.wait = WebDriverWait(driver, config.page_timeout)

    def fetch_page(self) -> None:
        log.info("Carregando página de destino: %s", TARGET_URL)
        self.driver.get(TARGET_URL)
        self.wait.until(EC.presence_of_element_located((By.TAG_NAME, "body")))
        # Aguarda conteúdo dinâmico (lazy load / JS)
        time.sleep(3)

    def _find_sap_section_text(self) -> Optional[str]:
        """Localiza o bloco de texto correspondente à seção 'Mastersaf DFe'."""
        body_text = self.driver.find_element(By.TAG_NAME, "body").text

        # Tenta localizar cabeçalhos h2/h3/h4 com o texto "Conector SAP"
        for tag in ("h1","h2", "h3", "h4", "h5", "strong", "b"):
            headers = self.driver.find_elements(By.TAG_NAME, tag)
            for h in headers:
                if any(kw in h.text.lower() for kw in self.SECTION_KEYWORDS):
                    log.info("Seção '%s' encontrada via tag <%s>.", h.text.strip(), tag)
                    # Pega o texto do elemento pai ou dos próximos ~500 chars no body
                    parent_text = h.find_element(By.XPATH, "..").text
                    if VERSION_PATTERN.search(parent_text):
                        return parent_text

        # Fallback: busca direta no texto completo da página
        log.warning("Cabeçalho 'Mastersaf DFe' não localizado via DOM; buscando no texto completo.")
        idx = -1
        for kw in self.SECTION_KEYWORDS:
            idx = body_text.lower().find(kw)
            if idx != -1:
                break
        if idx == -1:
            return None
        return body_text[idx : idx + 600]

    def extract(self) -> Optional[VersionInfo]:
        section_text = self._find_sap_section_text()
        if not section_text:
            log.error("Seção 'Mastersaf DFe' não encontrada na página.")
            return None

        match = VERSION_PATTERN.search(section_text)
        if not match:
            log.error("Padrão de versão não encontrado no trecho: %.200s", section_text)
            return None

        version = VersionInfo(version=match.group(1), date=match.group(2))
        log.info("Versão extraída: %s", version)
        return version


# ─────────────────────────────────────────────
# Persistência local
# ─────────────────────────────────────────────
class VersionStorage:
    def __init__(self, path: Path = VERSION_FILE):
        self.path = path

    def load(self) -> Optional[VersionInfo]:
        if not self.path.exists():
            log.info("Arquivo '%s' não encontrado; primeira execução.", self.path)
            return None
        raw = self.path.read_text(encoding="utf-8").strip()
        match = VERSION_PATTERN.search(raw)
        if match:
            return VersionInfo(version=match.group(1), date=match.group(2))
        # Formato simples "X.Y.Z"
        simple = re.match(r"(\d+\.\d+[\.\d]*)", raw)
        if simple:
            return VersionInfo(version=simple.group(1), date="")
        log.warning("Conteúdo de '%s' não reconhecido: %s", self.path, raw)
        return None

    def save(self, info: VersionInfo) -> None:
        self.path.write_text(str(info), encoding="utf-8")
        log.info("Arquivo '%s' atualizado com: %s", self.path, info)


# ─────────────────────────────────────────────
# Serviço de e-mail
# ─────────────────────────────────────────────
class EmailNotifier:
    def __init__(self, config: AppConfig):
        self.config = config

    def send(self, old: Optional[VersionInfo], new: VersionInfo) -> None:
        old_str = str(old) if old else "N/A (primeira execução)"
        subject = f"[DFE] Nova versão do Printer disponível: {new.version}"
        body_html = f"""
        <html><body>
        <h2>🔔 Nova versão detectada – Mastersaf DFe (Printer DFE)</h2>
        <table border="1" cellpadding="6" cellspacing="0">
            <tr><th>Versão anterior</th><td>{old_str}</td></tr>
            <tr><th>Nova versão</th><td><b>{new}</b></td></tr>
        </table>
        <p>Acesse o portal para mais detalhes:<br>
        <a href="{TARGET_URL}">{TARGET_URL}</a></p>
        <hr><small>Mensagem gerada automaticamente por script, em casos de duvidas acionar Frederico Almeida - Multitech 2026</small>
        </body></html>
        """

        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = self.config.email_from
        msg["To"] = ", ".join(self.config.email_to)
        msg.attach(MIMEText(body_html, "html", "utf-8"))

        try:
            with smtplib.SMTP(self.config.smtp_host, self.config.smtp_port, timeout=15) as srv:
                srv.ehlo()
                srv.starttls()
                srv.login(self.config.smtp_user, self.config.smtp_pass)
                srv.sendmail(self.config.email_from, self.config.email_to, msg.as_string())
            log.info("E-mail enviado para: %s", self.config.email_to)
        except smtplib.SMTPException as exc:
            log.error("Falha ao enviar e-mail: %s", exc)
            raise


# ─────────────────────────────────────────────
# Orquestrador principal
# ─────────────────────────────────────────────
class DFEVersionChecker:
    def __init__(self, config: AppConfig):
        self.config  = config
        self.storage = VersionStorage()
        self.notifier = EmailNotifier(config)

    def run(self) -> None:
        log.info("=== Iniciando verificação de versão DFE ===")
        saved_version = self.storage.load()
        log.info("Versão salva localmente: %s", saved_version or "nenhuma")

        with BrowserManager(self.config) as driver:
            auth = AuthService(driver, self.config)
            # Faz login apenas se necessário
            auth.login()
            if not auth.is_logged_in():
                raise RuntimeError("Autenticação falhou; sessão não confirmada.")

            extractor = VersionExtractor(driver, self.config)
            extractor.fetch_page()
            current_version = extractor.extract()

        if current_version is None:
            log.error("Não foi possível extrair a versão. Encerrando sem alterações.")
            return

        if current_version != saved_version:
            log.info("Nova versão detectada! %s → %s", saved_version, current_version)
            self.storage.save(current_version)
            self.notifier.send(old=saved_version, new=current_version)
            log.info("Arquivo atualizado e e-mail enviado.")
        else:
            log.info("Versão sem alteração: %s. Nada a fazer.", current_version)

        log.info("=== Verificação concluída ===")


# ─────────────────────────────────────────────
# Entry-point
# ─────────────────────────────────────────────
def main() -> None:
    if not CONFIG_FILE.exists():
        log.critical("Arquivo '%s' não encontrado. Crie-o antes de executar.", CONFIG_FILE)
        raise SystemExit(1)

    try:
        config = AppConfig.from_file(CONFIG_FILE)
        checker = DFEVersionChecker(config)
        checker.run()
    except (RuntimeError, WebDriverException) as exc:
        log.critical("Erro crítico durante execução: %s", exc)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()


