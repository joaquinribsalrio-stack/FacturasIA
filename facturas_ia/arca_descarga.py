"""Descarga automática de «Mis Comprobantes › Recibidos» de ARCA.

Se abre una ventana de Edge en el login de ARCA: el usuario escribe su CUIT y su clave fiscal (el programa NUNCA
la ve ni la guarda). Desde ahí sigue solo: entra a Mis Comprobantes, y por cada empresa que representa elige
Recibidos, pone el período, busca y exporta a Excel. Si un paso no sale solo (ARCA cambió la página, un aviso
nuevo…), se le pide al usuario que lo haga a mano en la misma ventana y se sigue esperando: la descarga se toma
igual.

Cada paso deja una copia de la página en arca_debug/ (solo HTML, sin claves) para poder ajustar si ARCA cambia.
"""
import re
import time
from datetime import date
from pathlib import Path

from .config import BASE

URL_LOGIN = "https://auth.afip.gob.ar/contribuyente_/login.xhtml"
CARPETA = BASE / "arca_descargas"
CARPETA_PERFIL = BASE / "arca_navegador"  # recuerda el CUIT de ingreso (la clave la maneja Edge, si se la dejás)
CARPETA_DEBUG = BASE / "arca_debug"
ESPERA_LOGIN = 300  # segundos para que el usuario ingrese
# Las empresas que se bajan (las demás personas que representa el usuario, como la propia, se saltean)
EMPRESAS = {"30716276348": "AJO", "30718470737": "NYMA", "30718061829": "TUYA", "30718465733": "CDC"}


class Cancelado(Exception):
    pass


def _cuit(t: str) -> str:
    return re.sub(r"\D", "", t or "")


class DescargaArca:
    def __init__(self, avisar, cancelado=lambda: False, cuit: str = ""):
        """avisar(texto): mensajes para la ventana. cancelado(): True si el usuario apretó Cancelar."""
        self.avisar = avisar
        self.cancelado = cancelado
        self.cuit = _cuit(cuit)
        self.ctx = None
        self.pw = None

    # ---------- utilidades ----------
    def _foto(self, page, nombre: str):
        try:
            CARPETA_DEBUG.mkdir(exist_ok=True)
            (CARPETA_DEBUG / f"{time.strftime('%H%M%S')} {nombre}.html").write_text(page.content(), encoding="utf-8")
        except Exception:
            pass

    def _revisar(self):
        if self.cancelado():
            raise Cancelado()
        if self.ctx is not None and not self._abierta():
            raise RuntimeError("Se cerró la ventana de ARCA antes de terminar.")

    def _abierta(self) -> bool:
        """Solo cuenta como cerrada si se cerró el navegador entero (al ingresar, ARCA cierra y abre pestañas)."""
        if getattr(self, "_cerrado", False):
            return False
        try:
            urls = " | ".join(p.url for p in self.ctx.pages)
        except Exception:
            return True
        if urls != getattr(self, "_urls", None):
            self._urls = urls
            self._anotar("páginas: " + (urls or "(ninguna)"))
        return True

    def _pausa(self, seg: float):
        """Espera dejando que Playwright procese lo que pasa en Edge (con time.sleep no se entera de las
        páginas nuevas ni de los cambios de dirección)."""
        try:
            pags = [p for p in self.ctx.pages if not p.is_closed()]
            if pags:
                pags[-1].wait_for_timeout(seg * 1000)
                return
        except Exception:
            pass
        time.sleep(seg)

    def _esperar(self, condicion, segundos: float, cada=0.5):
        """Espera hasta que condicion() devuelva algo; None si se acabó el tiempo."""
        fin = time.time() + segundos
        while time.time() < fin:
            self._revisar()
            try:
                r = condicion()
            except Exception:
                r = None
            if r:
                return r
            self._pausa(cada)
        return None

    def _pagina_mcmp(self):
        for p in reversed(self.ctx.pages):
            if "/mcmp/" in p.url and not p.is_closed():
                return p
        return None

    @staticmethod
    def _clic_texto(page, *textos, timeout=4000) -> bool:
        for t in textos:
            for loc in (page.get_by_role("button", name=t), page.get_by_role("link", name=t), page.get_by_text(t)):
                try:
                    loc.first.click(timeout=timeout)
                    return True
                except Exception:
                    pass
        return False

    # ---------- pasos ----------
    def _ingresar(self):
        page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        page.goto(URL_LOGIN)
        if self.cuit and self._poner_cuit(page):
            self.avisar("Poné tu clave fiscal en la ventana de ARCA que se abrió y apretá Ingresar. "
                        "El resto lo hace el programa.")
        else:
            self.avisar("Ingresá con tu CUIT y tu clave fiscal en la ventana de ARCA que se abrió. "
                        "El resto lo hace el programa.")
        ok = self._esperar(lambda: self._pagina_mcmp() or self._portal(), ESPERA_LOGIN, 1)
        if not ok:
            raise RuntimeError("No se ingresó a ARCA a tiempo (5 minutos). Volvé a probar.")
        self._anotar("ingresó: " + " | ".join(p.url for p in self.ctx.pages))
        portal = self._esperar(self._portal, 5) or page
        if not portal or portal.is_closed():
            portal = self.ctx.pages[-1] if self.ctx.pages else self.ctx.new_page()
        return portal

    def _poner_cuit(self, page) -> bool:
        """Completa el CUIT y pasa a la pantalla de la clave. La clave la escribe siempre el usuario."""
        try:
            caja = page.locator("input[id$='username'], input[name$='username']").first
            caja.wait_for(timeout=15000)
            caja.fill(self.cuit)
            if not self._clic_css(page, "[id$='btnSiguiente']"):
                self._clic_texto(page, "Siguiente")
            clave = page.locator("input[type=password]").first
            clave.wait_for(timeout=15000)
            clave.focus()
            page.bring_to_front()
            return True
        except Exception:
            self._foto(page, "login")
            return False

    def _portal(self):
        """La página después del login: de ARCA/AFIP, fuera de auth (el login) y ya cargada."""
        for p in self.ctx.pages:
            u = p.url.lower()
            if re.search(r"afip\.gob\.ar|arca\.gob\.ar", u) and "auth." not in u and "/mcmp/" not in u:
                return p
        return None

    def _anotar(self, texto: str):
        try:
            CARPETA_DEBUG.mkdir(exist_ok=True)
            with open(CARPETA_DEBUG / "pasos.txt", "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%d/%m %H:%M:%S')} {texto}\n")
        except OSError:
            pass

    def _abrir_mis_comprobantes(self, portal):
        """Abre Mis Comprobantes desde el portal, en una pestaña nueva (cierra la anterior). Es la única entrada
        que ARCA acepta: ir directo a una dirección de Mis Comprobantes da una página de bloqueo."""
        for p in list(self.ctx.pages):
            if "/mcmp/" in p.url and not p.is_closed():
                p.close()
        portal.bring_to_front()
        try:
            portal.wait_for_load_state("networkidle", timeout=30000)
        except Exception:
            pass
        self._pausa(3)  # el portal arma los servicios después de cargar
        self._foto(portal, "portal")
        # 1) el acceso directo en «Mis servicios»; 2) el buscador del portal
        intentos = [lambda: portal.get_by_text("Mis Comprobantes", exact=False).first.click(timeout=5000)]

        def por_buscador():
            caja = portal.locator("input[type=search], input#buscadorInput, input[placeholder*='Busc']").first
            caja.click(timeout=5000)
            caja.fill("Mis Comprobantes")
            self._pausa(1.5)
            portal.get_by_text("Mis Comprobantes", exact=False).last.click(timeout=5000)
        intentos.append(por_buscador)
        for intento in intentos:
            try:
                intento()
            except Exception:
                continue
            p = self._esperar(self._pagina_mcmp, 20)
            if p:
                return p
        self.avisar("No encontré «Mis Comprobantes» en el portal: abrilo vos (buscalo arriba en el portal) "
                    "y sigo yo desde ahí.")
        p = self._esperar(self._pagina_mcmp, 240, 1)
        if not p:
            raise RuntimeError("No se abrió Mis Comprobantes.")
        return p

    def _representados(self, page) -> list[dict]:
        """Las personas para elegir: [{idx, nombre, cuit}]. Vacío si el usuario no representa a nadie más.

        ARCA las muestra como paneles «<a class=panel onclick="...idcontribuyente').value='N'...">» con el
        nombre en un <h3> y el CUIT en un <small>."""
        try:
            page.wait_for_load_state("networkidle", timeout=30000)
        except Exception:
            pass
        self._foto(page, "mcmp inicio")
        return page.evaluate(r"""() => [...document.querySelectorAll("a[onclick*='idcontribuyente']")].map(a => {
            const m = (a.getAttribute('onclick') || '').match(/value\s*=\s*'(\d+)'/);
            const h = a.querySelector('h3, h2'), sm = a.querySelector('small, p');
            const cuit = ((sm && sm.innerText) || a.innerText).replace(/\D/g, '').slice(-11);
            let nombre = h ? h.innerText : a.innerText;
            if (sm) nombre = nombre.replace(sm.innerText, '');
            return {idx: m ? m[1] : null, nombre: nombre.replace(/\s+/g, ' ').trim(), cuit};
          }).filter(x => x.idx !== null && x.cuit.length === 11)
            .filter((x, i, arr) => arr.findIndex(y => y.cuit === x.cuit) === i)""")

    def _elegir(self, page, idx: str):
        page.locator(f"a[onclick*=\"value='{idx}'\"]").first.click(timeout=10000)
        try:
            page.wait_for_load_state("networkidle", timeout=30000)
        except Exception:
            pass
        self._pausa(1)
        self._foto(page, f"menu {idx}")

    def _recibidos(self, page, desde: date, hasta: date, destino: Path, quien: str) -> Path:
        page.wait_for_load_state("networkidle", timeout=30000)
        if "Recibidos" not in page.url:
            if not (self._clic_css(page, "#btnRecibidos, a[href*='omprobantesRecibidos']")
                    or self._clic_texto(page, "Recibidos")):
                raise RuntimeError("no encontré el botón Recibidos")
            try:
                page.wait_for_load_state("networkidle", timeout=30000)
            except Exception:
                pass
            self._pausa(1)
        if re.fullmatch(r"\s*BL\d+.*", page.inner_text("body")[:80] or ""):
            raise RuntimeError("ARCA bloqueó la página (código " + page.inner_text("body").strip()[:40] + ")")
        self._foto(page, f"recibidos {quien}")
        rango = f"{desde:%d/%m/%Y} - {hasta:%d/%m/%Y}"
        puesto = page.evaluate("""r => {
          const el = document.querySelector('#fechaEmision') || document.querySelector('input[name=fechaEmision]')
                  || [...document.querySelectorAll('input')].find(i => /fecha/i.test(i.id + i.name));
          if (!el) return false;
          el.removeAttribute('readonly');
          el.value = r;
          if (window.jQuery) {
            const $el = window.jQuery(el), drp = $el.data('daterangepicker');
            if (drp) { const [a, b] = r.split(' - '); drp.setStartDate(a); drp.setEndDate(b); }
            $el.trigger('change');
          }
          el.dispatchEvent(new Event('change', {bubbles: true}));
          return el.value;
        }""", rango)
        if not puesto:
            raise RuntimeError("no encontré el campo de fechas")
        if not (self._clic_texto(page, "Buscar") or self._clic_css(page, "#buscarComprobantes")):
            raise RuntimeError("no encontré el botón Buscar")
        # resultado: la tabla o el aviso de que no hay comprobantes
        hay = self._esperar(lambda: page.evaluate("""() => {
          const t = document.body.innerText;
          if (/no se encontraron|no existen comprobantes|sin resultados/i.test(t)) return 'vacio';
          const b = [...document.querySelectorAll('button, a')].find(x => /excel/i.test(x.innerText || x.title || ''));
          return b && b.offsetParent ? 'ok' : null;
        }"""), 90)
        self._foto(page, f"resultado {quien}")
        if hay == "vacio":
            return None
        if not hay:
            raise RuntimeError("ARCA no devolvió el resultado de la búsqueda")
        with page.expect_download(timeout=60000) as dl:
            if not self._clic_texto(page, "Excel"):
                page.locator("button.buttons-excel, a.buttons-excel").first.click(timeout=5000)
        dl.value.save_as(destino)
        return destino

    @staticmethod
    def _clic_css(page, css) -> bool:
        try:
            page.locator(css).first.click(timeout=4000)
            return True
        except Exception:
            return False

    def _esperar_descarga_manual(self, page, destino: Path, quien: str):
        """Si algo no salió solo: el usuario lo hace a mano y acá se toma el Excel que baje."""
        self.avisar(f"No pude completarlo solo para {quien}. En la ventana de ARCA: Recibidos › poné las fechas › "
                    "Buscar › Excel. Apenas lo bajes, sigo yo.")
        fin = time.time() + 300
        while time.time() < fin:
            self._revisar()
            try:
                with self.ctx.expect_event("download", timeout=2000) as dl:
                    pass
            except Exception:
                continue
            dl.value.save_as(destino)
            return destino
        return None

    # ---------- todo ----------
    def bajar(self, desde: date, hasta: date, cuits: list[str] | None = None) -> list[Path]:
        """Baja un Excel por empresa. cuits: cuáles (None = todas las que aparezcan)."""
        from playwright.sync_api import sync_playwright
        CARPETA.mkdir(exist_ok=True)
        self.pw = sync_playwright().start()
        archivos = []
        try:
            self.ctx = self.pw.chromium.launch_persistent_context(
                str(CARPETA_PERFIL), channel="msedge", headless=False, accept_downloads=True,
                viewport=None, args=["--start-maximized"])
            self._cerrado = False
            self.ctx.on("close", lambda *_: setattr(self, "_cerrado", True))
            portal = self._ingresar()
            self.avisar("Abriendo Mis Comprobantes…")
            page = self._abrir_mis_comprobantes(portal)
            empresas = self._representados(page)
            self._anotar("empresas: " + ", ".join(f"{e['nombre']} {e['cuit']}" for e in empresas))
            if empresas:
                quiero = set(cuits or EMPRESAS)
                elegidas = [e for e in empresas if e["cuit"] in quiero] or empresas
            else:  # no representa a nadie más: entra directo a su menú
                elegidas = [{"idx": None, "nombre": "", "cuit": ""}]
            for i, e in enumerate(elegidas, 1):
                self._revisar()
                quien = EMPRESAS.get(e["cuit"]) or e["nombre"] or e["cuit"] or "la empresa"
                self.avisar(f"Bajando recibidos de {quien} ({i} de {len(elegidas)})…")
                destino = CARPETA / f"Recibidos {quien} {e['cuit']} {desde:%Y%m%d}-{hasta:%Y%m%d}.xlsx"
                try:
                    if i > 1:  # para cambiar de empresa se vuelve a entrar desde el portal
                        page = self._abrir_mis_comprobantes(portal)
                        self._representados(page)
                    if e["idx"] is not None:
                        self._elegir(page, e["idx"])
                    r = self._recibidos(page, desde, hasta, destino, quien)
                    if r is None:
                        self.avisar(f"{quien}: no hay comprobantes recibidos en el período.")
                        continue
                except Cancelado:
                    raise
                except Exception as ex:
                    self._foto(page, f"error {quien}")
                    self.avisar(f"{quien}: {ex}")
                    r = self._esperar_descarga_manual(page, destino, quien)
                if r:
                    archivos.append(r)
            return archivos
        finally:
            try:
                if self.ctx and self._abierta():
                    self.ctx.close()
            except Exception:
                pass  # ya estaba cerrada: no tapar el error de verdad
            finally:
                self.pw.stop()
