"""Conexión directa con Google Drive (API REST v3), sin librerías de Google.

- Autorización: OAuth de "app de escritorio" con PKCE. Se abre el navegador, el usuario elige su cuenta y
  autoriza; Google vuelve a http://127.0.0.1:<puerto> donde la app recibe el código. Se guarda el
  refresh token en config.json (no vence si la app de Google Cloud está publicada "En producción").
- Carpeta: la que elige el usuario (pegando el link). Adentro se usan (o se crean) "Por cargar" y "Cargadas".
- Al terminar de cargar una factura, su archivo se mueve de "Por cargar" a "Cargadas".
"""
import base64
import hashlib
import http.server
import json
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/drive/v3"
ALCANCE = "https://www.googleapis.com/auth/drive"
CARPETA = "application/vnd.google-apps.folder"
POR_CARGAR, CARGADAS = "Por cargar", "Cargadas"
TIPOS = ("application/pdf", "image/jpeg", "image/png", "image/webp")


class ErrorDrive(Exception):
    pass


def credenciales_de_archivo(ruta: Path) -> tuple[str, str]:
    """(client_id, client_secret) del JSON que se descarga de Google Cloud (ID de cliente OAuth, app de escritorio)."""
    try:
        d = json.loads(Path(ruta).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ErrorDrive(f"No se pudo leer el archivo: {e}")
    c = d.get("installed") or d.get("web") or {}
    if not (c.get("client_id") and c.get("client_secret")):
        raise ErrorDrive("Ese archivo no es de un «ID de cliente OAuth» de Google (tipo App de escritorio).")
    if "installed" not in d:
        raise ErrorDrive("Esas credenciales son de tipo «Aplicación web»: creá un ID de cliente de tipo "
                         "«App de escritorio».")
    return c["client_id"], c["client_secret"]


def id_de_carpeta(texto: str) -> str:
    """El ID desde el link de la carpeta (https://drive.google.com/drive/folders/<ID>…) o el ID pegado solo."""
    texto = texto.strip()
    m = re.search(r"/folders/([A-Za-z0-9_-]{10,})", texto) or re.search(r"[?&]id=([A-Za-z0-9_-]{10,})", texto)
    if m:
        return m.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]{10,}", texto):
        return texto
    raise ErrorDrive("Pegá el link de la carpeta de Drive (el que se ve en la barra del navegador al abrirla).")


# ---------- autorización ----------
def autorizar(client_id: str, client_secret: str, espera=300) -> str:
    """Abre el navegador para que el usuario autorice. Devuelve el refresh token."""
    verificador = secrets.token_urlsafe(64)
    desafio = base64.urlsafe_b64encode(hashlib.sha256(verificador.encode()).digest()).rstrip(b"=").decode()
    estado = secrets.token_urlsafe(16)
    recibido = {}

    class Receptor(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if "code" not in q and "error" not in q:
                self.send_response(404)
                self.end_headers()
                return
            recibido.update({k: v[0] for k, v in q.items()})
            ok = "code" in q and q.get("state", [""])[0] == estado
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            msg = ("Listo: volvé a FacturasIA para terminar de conectar. Ya podés cerrar esta pestaña."
                   if ok else "No se autorizó la conexión. Volvé a FacturasIA e intentá de nuevo.")
            self.wfile.write(f"<html><body style='font-family:Segoe UI;padding:40px'><h2>{msg}</h2>"
                             "</body></html>".encode())

        def log_message(self, *a):
            pass

    servidor = http.server.HTTPServer(("127.0.0.1", 0), Receptor)
    redirect = f"http://127.0.0.1:{servidor.server_port}"
    hilo = threading.Thread(target=servidor.serve_forever, daemon=True)
    hilo.start()
    try:
        url = AUTH + "?" + urllib.parse.urlencode({
            "client_id": client_id, "redirect_uri": redirect, "response_type": "code", "scope": ALCANCE,
            "access_type": "offline", "prompt": "consent", "state": estado,
            "code_challenge": desafio, "code_challenge_method": "S256"})
        webbrowser.open(url)
        limite = time.time() + espera
        while not recibido and time.time() < limite:
            time.sleep(0.2)
    finally:
        servidor.shutdown()
        servidor.server_close()
    if not recibido:
        raise ErrorDrive("Se terminó el tiempo para autorizar en el navegador. Volvé a apretar «Conectar con Google».")
    if "error" in recibido or recibido.get("state") != estado:
        raise ErrorDrive("No se autorizó la conexión en el navegador"
                         + (f" ({recibido['error']})" if "error" in recibido else "") + ".")
    tok = _post_form(TOKEN, {"code": recibido["code"], "client_id": client_id, "client_secret": client_secret,
                             "redirect_uri": redirect, "grant_type": "authorization_code",
                             "code_verifier": verificador})
    if not tok.get("refresh_token"):
        raise ErrorDrive("Google no devolvió el permiso permanente. Quitá el acceso de FacturasIA en "
                         "myaccount.google.com › Seguridad › Apps con acceso, y volvé a conectar.")
    return tok["refresh_token"]


def _post_form(url: str, datos: dict) -> dict:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(datos).encode(), method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            d = json.loads(e.read())
        except Exception:
            d = {}
        if d.get("error") == "invalid_grant":
            raise ErrorDrive("El permiso de Google venció o se revocó: volvé a «Conectar con Google» en "
                             "Configuración. (Si pasa cada 7 días, publicá la app en Google Cloud: "
                             "Pantalla de consentimiento › Publicar app.)")
        if d.get("error") in ("invalid_client", "unauthorized_client"):
            raise ErrorDrive("Google rechazó las credenciales: volvé a cargar el archivo de credenciales.")
        raise ErrorDrive(f"Google respondió error {e.code}: {d.get('error_description') or d.get('error') or ''}")
    except (urllib.error.URLError, TimeoutError) as e:
        raise ErrorDrive(f"No se pudo conectar con Google ({getattr(e, 'reason', e)}). ¿Hay internet?")


# ---------- API ----------
class Drive:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self._token, self._vence, self._rt = None, 0.0, None

    @staticmethod
    def configurado(cfg: dict) -> bool:
        return all(cfg.get(k) for k in ("google_client_id", "google_client_secret", "google_refresh_token",
                                        "drive_carpeta_id"))

    def _acceso(self) -> str:
        if self._token and time.time() < self._vence - 60 and self._rt == self.cfg.get("google_refresh_token"):
            return self._token
        self._rt = self.cfg.get("google_refresh_token")
        if not self.cfg.get("google_refresh_token"):
            raise ErrorDrive("Google Drive no está conectado: hacelo en ⚙ Configuración.")
        tok = _post_form(TOKEN, {"client_id": self.cfg["google_client_id"],
                                 "client_secret": self.cfg["google_client_secret"],
                                 "refresh_token": self.cfg["google_refresh_token"], "grant_type": "refresh_token"})
        self._token, self._vence = tok["access_token"], time.time() + float(tok.get("expires_in", 3600))
        return self._token

    def _pedir(self, metodo: str, ruta: str, params: dict | None = None, cuerpo: dict | None = None,
               crudo=False):
        url = API + ruta + ("?" + urllib.parse.urlencode(params) if params else "")
        datos = json.dumps(cuerpo).encode() if cuerpo is not None else None
        for intento in (1, 2):
            req = urllib.request.Request(url, data=datos, method=metodo, headers={
                "Authorization": f"Bearer {self._acceso()}", "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=120) as r:
                    contenido = r.read()
                    return contenido if crudo else (json.loads(contenido) if contenido else {})
            except urllib.error.HTTPError as e:
                if e.code == 401 and intento == 1:
                    self._token = None  # venció el acceso: se pide otro y se reintenta
                    continue
                try:
                    msg = json.loads(e.read()).get("error", {}).get("message", "")
                except Exception:
                    msg = ""
                if e.code == 404:
                    raise ErrorDrive("No se encontró la carpeta o el archivo en Drive (¿se borró o no tenés acceso?).")
                if e.code == 403:
                    raise ErrorDrive(f"Drive no dio permiso: {msg or 'revisá que la API de Drive esté habilitada'}")
                raise ErrorDrive(f"Drive respondió error {e.code}: {msg}")
            except (urllib.error.URLError, TimeoutError) as e:
                raise ErrorDrive(f"No se pudo conectar con Google Drive ({getattr(e, 'reason', e)}). ¿Hay internet?")

    def usuario(self) -> str:
        u = self._pedir("GET", "/about", {"fields": "user(emailAddress)"}).get("user", {})
        return u.get("emailAddress", "")

    def carpeta(self, carpeta_id: str) -> dict:
        d = self._pedir("GET", f"/files/{carpeta_id}", {"fields": "id,name,mimeType", "supportsAllDrives": "true"})
        if d.get("mimeType") != CARPETA:
            raise ErrorDrive("Ese link no es de una carpeta de Drive.")
        return d

    def _buscar(self, q: str, campos: str) -> list[dict]:
        res, pagina = [], None
        while True:
            p = {"q": q, "fields": f"nextPageToken,files({campos})", "pageSize": "200", "orderBy": "modifiedTime desc",
                 "supportsAllDrives": "true", "includeItemsFromAllDrives": "true"}
            if pagina:
                p["pageToken"] = pagina
            d = self._pedir("GET", "/files", p)
            res += d.get("files", [])
            pagina = d.get("nextPageToken")
            if not pagina:
                return res

    def subcarpetas(self, raiz_id: str) -> dict:
        """{"Por cargar": id, "Cargadas": id} dentro de la carpeta elegida (las crea si no están)."""
        res = {}
        for nombre in (POR_CARGAR, CARGADAS):
            q = (f"'{raiz_id}' in parents and mimeType = '{CARPETA}' and trashed = false "
                 f"and name = '{nombre}'")
            hallada = self._buscar(q, "id,name")
            if hallada:
                res[nombre] = hallada[0]["id"]
            else:
                res[nombre] = self._pedir("POST", "/files", {"supportsAllDrives": "true"},
                                          {"name": nombre, "mimeType": CARPETA, "parents": [raiz_id]})["id"]
        return res

    def archivos(self, carpeta_id: str) -> list[dict]:
        """Facturas de la carpeta (PDF y fotos), las más nuevas primero."""
        tipos = " or ".join(f"mimeType = '{t}'" for t in TIPOS)
        return self._buscar(f"'{carpeta_id}' in parents and trashed = false and ({tipos})",
                            "id,name,mimeType,modifiedTime,size")

    def descargar(self, archivo: dict, carpeta: Path) -> Path:
        carpeta.mkdir(parents=True, exist_ok=True)
        nombre = re.sub(r'[\\/:*?"<>|]', "_", archivo["name"])
        destino = carpeta / f"{archivo['id'][:8]}_{nombre}"
        if not destino.exists() or destino.stat().st_size != int(archivo.get("size") or -1):
            destino.write_bytes(self._pedir("GET", f"/files/{archivo['id']}",
                                            {"alt": "media", "supportsAllDrives": "true"}, crudo=True))
        return destino

    def mover(self, archivo_id: str, de: str, a: str) -> None:
        self._pedir("PATCH", f"/files/{archivo_id}", {"addParents": a, "removeParents": de,
                                                      "supportsAllDrives": "true", "fields": "id"}, cuerpo={})
