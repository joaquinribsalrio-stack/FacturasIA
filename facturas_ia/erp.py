"""Manejo del ERP web con Playwright (Edge), igual que lo haría una persona.

Cada carga es idempotente: antes de hacer un paso se mira el estado real de la
OC en el ERP (arreglo OCS de la página) y solo se hace lo que falta. Así, si
el ERP falla a mitad de camino, volver a cargar retoma sin duplicar.
"""
import re
import time
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

from . import config
from .config import CARPETA_CAPTURAS
from . import control
from .estado import importes_factura, total_a_pagar

# Resumen de cada OC tal como la tiene cargada la página
JS_MAPEO_OC = r"""o => ({
  id: o.id, numero: o.numero || '', proveedor: o.proveedor || '', fechaEmision: o.fechaEmision || '',
  estado: o.estado || '', centro: o.centroCosto || '', nota: o.nota || '',
  nRemitos: (o.remitos || []).length, nFacturas: (o.facturas || []).filter(f => f.tipo !== 'nc').length,
  recibida: (o.lineas || []).length > 0 && o.lineas.every(l => (Number(l.cantidadRecibida) || 0) >= (Number(l.cantidadPedida) || 0)),
  facturaMonto: Number(o.facturaMonto) || 0,
  nrosFactura: [...(o.facturas || []).filter(f => f.tipo !== 'nc').map(f => f.numero || ''),
                (o.facturaNumero || '').replace(/\s*\+\d+ NC$/, '')].filter(Boolean),
  ncs: (o.facturas || []).filter(f => f.tipo === 'nc').map(f => f.numero || ''),
  comprobantes: (o.facturas || []).map(f => ({id: f.id || '', numero: f.numero || '', fecha: f.fecha || '',
                                              tipo: f.tipo === 'nc' ? 'nc' : 'factura', monto: Number(f.monto) || 0})),
  total: (o.lineas || []).reduce((s, l) => s + (Number(l.cantidadPedida) || 0) * (Number(l.precioUnitario) || 0), 0),
  pagos: (o.pagos || []).map(p => ({fecha: p.fecha || p.ordenFecha || '', medio: p.medio || '', monto: Number(p.monto) || 0})),
  lineas: (o.lineas || []).map(l => ({categoria: l.categoria || '', producto: l.producto || '',
                                      cantidad: Number(l.cantidadPedida) || 0, precio: Number(l.precioUnitario) || 0,
                                      recibida: Number(l.cantidadRecibida) || 0, unidad: l.unidad || ''}))
})"""
JS_OCS = f"() => OCS.map({JS_MAPEO_OC})"
JS_UNA_OC = f"id => {{ const o = OCS.find(x => x.id === id); return o ? ({JS_MAPEO_OC})(o) : null; }}"

# Relee la OC desde la base con la misma consulta que usa el ERP (verificarOC) y compara
# la huella fpOC (estado, remitos, facturas, pagos, montos) con la que muestra la pantalla.
JS_CONFIRMAR = r"""async id => {
  const l = ocById(id);
  if (!l) return {ok: false, motivo: 'la OC no está en la pantalla'};
  const r = await leerDelBackend('oc', {id});
  if (!r.ok) return {ok: false, motivo: r.error || 'sin respuesta del servidor'};
  const d = r.datos || {};
  if (d.error) return {ok: null, motivo: d.error};
  if (!d.found) return {ok: false, motivo: 'la OC todavía no está en la base'};
  return {ok: fpOC(d) === fpOC(l), motivo: 'base ' + fpOC(d) + ' ≠ pantalla ' + fpOC(l),
          numero: String(d.numero || ''), nota: String(d.nota || '')};
}"""

# Estado de la OC tal como está en la base (no en pantalla): recepción por cantidades,
# facturas, pagos y archivos que todavía no terminaron de subir.
JS_BASE = r"""async id => {
  const r = await leerDelBackend('oc', {id});
  if (!r.ok) return {ok: false, motivo: r.error || 'sin respuesta del servidor'};
  const d = r.datos || {};
  if (d.error) return {ok: null, motivo: d.error};
  if (!d.found) return {ok: false, motivo: 'la OC no está en la base'};
  const P = x => { try { return typeof x === 'string' ? JSON.parse(x || '[]') : (x || []); } catch (e) { return []; } };
  const lineas = P(d.lineas), remitos = P(d.remitos), facturas = P(d.facturas), pagos = P(d.pagos);
  return {ok: true,
    recibida: lineas.length > 0 && lineas.every(l => (Number(l.cantidadRecibida) || 0) >= (Number(l.cantidadPedida) || 0)),
    recibidas: lineas.map(l => Number(l.cantidadRecibida) || 0),
    nFacturas: facturas.filter(f => f.tipo !== 'nc').length,
    ncs: facturas.filter(f => f.tipo === 'nc').map(f => f.numero || ''),
    pagado: pagos.reduce((s, p) => s + (Number(p.monto) || 0), 0),
    pendientes: [...remitos, ...facturas].filter(x => x.archivoNombre && !x.archivoUrl).length};
}"""

# Estado en la base de un remito o comprobante (por su id dentro de la OC): está, y si ya tiene el link al archivo
JS_ARCHIVO_EN_BASE = r"""async ([id, itemId]) => {
  const r = await leerDelBackend('oc', {id});
  if (!r.ok) return {ok: false};
  const d = r.datos || {};
  if (d.error) return {ok: null};
  const P = x => { try { return typeof x === 'string' ? JSON.parse(x || '[]') : (x || []); } catch (e) { return []; } };
  const lineas = P(d.lineas);
  const it = [...P(d.remitos), ...P(d.facturas)].find(x => x.id === itemId);
  return {ok: true, esta: !!it, link: !!(it && it.archivoUrl),
          recibidas: lineas.map(l => Number(l.cantidadRecibida) || 0)};
}"""

# Vuelve a mandar solo el archivo (sin guardar la OC al lado, que es lo que a veces le pisa el link)
JS_REENVIAR = r"""([id, accion, itemId, campo]) => {
  const o = ocById(id), el = document.getElementById(campo);
  const f = el && el.files && el.files[0];
  if (!o || !f) return false;
  uploadArchivo(accion, o, f, itemId);
  return true;
}"""

JS_MAESTROS = r"""() => {
  const productos = {};
  for (const d of document.querySelectorAll('datalist[id^="cat_"]'))
    productos[d.id.slice(4)] = [...d.options].map(o => o.value);
  return {
    proveedores: [...document.querySelectorAll('#provlist option')].map(o => o.value),
    productos,
  };
}"""


# Pausas entre consultas a la base: seguidas al principio (casi siempre guarda en pocos segundos),
# más espaciadas después. La velocidad de Configuración las multiplica (0,5 a 2).
_ESPERAS = (1, 1, 1, 2, 2, 2, 3, 3, 3, 4, 4, 4, 5)


class ErrorCarga(Exception):
    pass


def _num(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else f"{x:.2f}"


class ERP:
    def __init__(self, cfg: dict, demo: bool, log):
        self.cfg = cfg
        self.demo = demo
        self.log = log
        self.ultimo_aviso = ""
        self.preguntar = None  # preguntar(texto) -> bool: muestra al usuario una pregunta del ERP
        self._pw = self._browser = self.page = None

    # ---------- sesión ----------
    def abrir(self):
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(channel="msedge", headless=not self.cfg["navegador_visible"])
        self.page = self._browser.new_page(viewport={"width": 1400, "height": 900})
        self.page.set_default_timeout(30000)
        self.page.on("dialog", self._dialogo)
        self._entrar()

    def cerrar(self):
        for x in (self._browser, self._pw):
            try:
                x and (x.close() if x is self._browser else x.stop())
            except Exception:
                pass
        self._pw = self._browser = self.page = None

    def _dialogo(self, d):
        # No aceptamos confirmaciones desconocidas: mejor que el paso falle y se vea.
        # Única excepción: «Ya existe la OC X con los mismos productos…» cuando X es otra compra
        # (el usuario dijo «No es esa OC», o X ya es de otro gasto): proveedores habituales, mismo monto.
        self.ultimo_aviso = d.message
        gemela = re.search(r"Ya existe la OC (\S+) de ", d.message or "")
        if gemela and gemela.group(1) in getattr(self, "gemelas_ok", {}):
            self.log(f"  El ERP avisa que la {gemela.group(1)} tiene los mismos productos y precios; "
                     f"es otra compra ({self.gemelas_ok[gemela.group(1)]}): se emite igual.")
            self.ultimo_aviso = ""
            d.accept()
            return
        # «El neto facturado acumulado ($X) supera lo recibido ($Y) en 1.4%. ¿Querés registrar la factura
        # igual?»: lo decide el usuario (se le muestra la pregunta en FacturasIA).
        if "supera lo recibido" in (d.message or "") and self.preguntar:
            si = self.preguntar(d.message)
            self.log(f"  El ERP avisó que la factura supera lo recibido: "
                     f"{'elegiste registrarla igual' if si else 'elegiste NO registrarla'}.")
            if si:
                self.ultimo_aviso = ""
                d.accept()
            else:
                self.ultimo_aviso = "NO REGISTRAR: " + d.message
                d.dismiss()
            return
        self.log(f"⚠ El ERP mostró un aviso y se canceló: {d.message}")
        d.dismiss()

    def _entrar(self):
        p = self.page
        p.goto(self.cfg["erp_url"])
        p.wait_for_selector("#demoBtn", state="attached")
        p.wait_for_function("() => typeof OCS !== 'undefined' && OCS.length > 0", timeout=90000)
        try:
            # Los maestros llegan en segundo plano, a veces después que las OC
            p.wait_for_function("() => PROVEEDORES.length > 0 && ARTICULOS.length > 0", timeout=30000)
        except Exception:
            self.log("  ⚠ Los maestros de proveedores/artículos tardan en cargar; las sugerencias pueden ser peores.")
        if self.demo:
            p.evaluate("toggleDemo()")
            p.wait_for_function("() => /salir demo/i.test(document.querySelector('#demoBtn').innerText)")
            self.log("ERP abierto en MODO PRUEBA (Demo): nada se guarda en la base real.")
            return
        if p.locator("#loginScreen").is_visible():
            if not self.cfg.get("clave_erp"):
                raise ErrorCarga("Falta la clave del ERP en Configuración.")
            p.select_option("#loginUser", label=self.cfg["usuario_erp"])
            p.fill("#loginPass", self.cfg["clave_erp"])
            p.evaluate("doLogin()")
            try:
                p.wait_for_selector("#loginScreen", state="hidden", timeout=15000)
            except Exception:
                raise ErrorCarga("No se pudo ingresar al ERP: revisá usuario y clave en Configuración.")
        # El botón dice "■ Salir demo" solo cuando el Demo está activo
        if "salir demo" in p.inner_text("#demoBtn").lower():
            raise ErrorCarga("El ERP quedó en modo Demo estando en modo real.")
        self.log(f"ERP abierto en MODO REAL como {self.cfg['usuario_erp']}.")

    def recargar(self):
        """Vuelve a leer todo desde la base (solo tiene sentido en modo real)."""
        if self.demo:
            return
        self._entrar()

    # ---------- lectura ----------
    def leer_ocs(self) -> list[dict]:
        return self.page.evaluate(JS_OCS)

    def leer_oc(self, oc_id: str) -> dict | None:
        return self.page.evaluate(JS_UNA_OC, oc_id)

    def leer_maestros(self) -> dict:
        m = self.page.evaluate(JS_MAESTROS)
        # Detalle para las facturas de proveedores: CUIT de cada proveedor y categoría/unidad de cada artículo
        m.update(self.page.evaluate("""() => ({
            proveedores_det: (typeof PROVEEDORES !== 'undefined' ? PROVEEDORES : []).map(p => ({
                proveedor: p.proveedor, razonSocial: p.razonSocial || '', cuit: String(p.cuit || ''),
                plazo: Number(p.plazo) || 0})),
            articulos: (typeof ARTICULOS !== 'undefined' ? ARTICULOS : []).map(a => ({
                codigo: String(a.codigo || ''), producto: a.producto, categoria: a.categoria, unidad: a.unidad || ''}))
        })"""))
        return m

    def buscar_por_etiqueta(self, mov_id: str) -> dict | None:
        return next((o for o in self.leer_ocs() if control.es_de(o["nota"], mov_id)), None)

    # ---------- helpers de UI ----------
    def _captura(self, nombre: str) -> Path:
        CARPETA_CAPTURAS.mkdir(exist_ok=True)
        ruta = CARPETA_CAPTURAS / f"{datetime.now():%Y%m%d_%H%M%S}_{nombre}.png"
        try:
            self.page.screenshot(path=str(ruta))
        except Exception:
            pass
        return ruta

    def _cerrar_drawer(self):
        if self.page.locator(".drawer.show").count():
            self.page.evaluate("closeDrawer()")
            self.page.wait_for_selector(".drawer.show", state="detached", timeout=5000)

    def _abrir_oc(self, oc_id: str):
        self._cerrar_drawer()
        self.page.evaluate("id => openOC(id)", oc_id)
        self.page.wait_for_selector(".drawer.show")

    def _ver_paso(self, selector: str, oc_id: str, paso: int):
        loc = self.page.locator(selector)
        if not loc.is_visible():
            self.page.evaluate(f"togglePaso('{oc_id}', {paso})")
        loc.wait_for(state="visible", timeout=8000)

    def _boton_drawer(self, texto: str):
        self.page.locator(".drawer.show button", has_text=texto).first.click()

    def _esperar(self, oc_id: str, condicion_js: str, que: str, timeout=120000, texto_nota: str = "",
                 confirmar=True):
        """Espera a que la OC cumpla la condición en pantalla y, en modo real, a que la base lo confirme.

        confirmar=False: lo confirma después _esperar_archivo_en_base (pasos con archivo)."""
        try:
            self.page.wait_for_function(
                f"id => {{ const o = OCS.find(x => x.id === id); return o && ({condicion_js}); }}",
                arg=oc_id, timeout=timeout)
        except Exception:
            raise ErrorCarga(f"El ERP no registró {que}")
        if confirmar:
            self._confirmar_en_base(oc_id, que, texto_nota)

    def _pausas(self, total: float):
        """Pausas entre consultas a la base hasta sumar `total` segundos (el límite no cambia con la velocidad)."""
        factor = config.velocidad(self.cfg)[1]
        suma, i = 0.0, 0
        while suma < total:
            espera = _ESPERAS[min(i, len(_ESPERAS) - 1)] * factor
            suma, i = suma + espera, i + 1
            yield espera

    def _tiempo(self, que: str, t0: float):
        self.log(f"  {que[0].upper() + que[1:]}: quedó en la base ({time.time() - t0:.0f} s).")

    def _confirmar_en_base(self, oc_id: str, que: str, texto_nota: str = ""):
        """La pantalla del ERP se actualiza antes de guardar: esto relee la base hasta que coincida.

        Si a los ~45 s no coincide, le pide al ERP que reenvíe la OC (pushOC, su propio
        reintento) y espera otro tanto. Si sigue sin quedar, la carga de esa fila falla.
        """
        if self.demo:
            return
        motivo = ""
        t0 = time.time()
        for ronda in (1, 2):
            for espera in self._pausas(45):
                time.sleep(espera)
                try:
                    r = self.page.evaluate(JS_CONFIRMAR, oc_id)
                except Exception as e:
                    r = {"ok": False, "motivo": str(e)}
                if r["ok"] is None:
                    if not getattr(self, "_aviso_sin_verif", False):
                        self.log(f"  ⚠ El servidor no permite verificar paso a paso ({r['motivo']}); "
                                 "se verifica todo al final recargando.")
                        self._aviso_sin_verif = True
                    return
                if r["ok"] and (not texto_nota or texto_nota in r["nota"]):
                    local = self.leer_oc(oc_id)
                    if r.get("numero") and local and r["numero"] != local["numero"]:
                        self.log(f"  El ERP renumeró la OC {local['numero']} → {r['numero']}.")
                    self._tiempo(que, t0)
                    return
                motivo = r["motivo"] if not r["ok"] else "la nota todavía no está en la base"
            if ronda == 1:
                self.log(f"  ⚠ {que}: la base no lo confirma ({motivo}). Reenviando…")
                self.page.evaluate("id => pushOC(ocById(id))", oc_id)
        raise ErrorCarga(f"El ERP no guardó {que} en la base ({motivo})")

    def _esperar_archivo_en_base(self, oc_id: str, que: str, condicion):
        """Espera a que termine la subida del archivo y revisa que el paso siga en la base.

        El ERP sube el archivo por otro camino (directo a Apps Script) y al anotar el link
        puede pisar la OC con una versión anterior: así se perdió la recepción de la OC-4521.
        Hasta que la subida no termina, no se avanza al paso siguiente.
        """
        if self.demo:
            return
        if not config.velocidad(self.cfg)[2]:
            # Velocidad «Máxima»: solo se confirma que el paso esté en la base, sin esperar la subida
            self._confirmar_en_base(oc_id, que)
            return
        b = {}
        t0 = time.time()
        sin_paso = None  # desde cuándo la base no tiene el paso aunque no queden archivos subiendo
        reenviado = False
        for espera in self._pausas(130):  # ~2 minutos
            time.sleep(espera)
            try:
                b = self.page.evaluate(JS_BASE, oc_id)
            except Exception as e:
                b = {"ok": False, "motivo": str(e)}
            if b["ok"] is None:
                return  # el servidor no permite consultar la OC: queda para la verificación final
            if not (b["ok"] and b["pendientes"] == 0):
                continue
            if condicion(b):
                self._tiempo(que, t0)
                return
            # Sin archivos pendientes y sin el paso: o todavía no se guardó, o la subida del archivo
            # pisó la OC. Se le da un margen y después se le pide al ERP que reenvíe lo que muestra.
            sin_paso = sin_paso or time.time()
            if time.time() - sin_paso > 15:
                if reenviado:
                    raise ErrorCarga(f"El ERP perdió {que} al guardar el archivo (falla de sincronización del ERP)")
                self.log(f"  ⚠ {que}: la base todavía no lo tiene. Reenviando…")
                self.page.evaluate("id => pushOC(ocById(id))", oc_id)
                reenviado, sin_paso = True, None
        if b.get("ok") and condicion(b):
            self.log(f"  ⚠ {que}: quedó guardada pero el link del archivo todavía no aparece en el ERP.")
            return
        raise ErrorCarga(f"{que.capitalize()} no quedó guardada en la base ({b.get('motivo', 'archivo sin subir')})")

    def _terminar_subidas(self, oc_id: str, debe: dict):
        """Solo en velocidad «Máxima», al terminar cada OC: espera a que suban sus archivos y revisa en la
        base que tenga todos los pasos. Así la OC siguiente de la cola arranca limpia.

        Sin esto, el ERP sigue subiendo los archivos de esta OC y, mientras falte el link, recarga todas
        las OC (a los 3, 9, 18 y 30 s) encima de la carga siguiente: la hace lenta y puede pisarle un paso.
        Si la base perdió un paso, falla y la OC se retoma en el reintento.
        """
        if self.demo or config.velocidad(self.cfg)[2]:
            return
        t0 = time.time()
        b = {}
        for espera in self._pausas(130):
            time.sleep(espera)
            try:
                b = self.page.evaluate(JS_BASE, oc_id)
            except Exception as e:
                b = {"ok": False, "motivo": str(e)}
            if b["ok"] is None:
                return  # el servidor no permite consultar la OC: queda para la verificación final
            if b["ok"] and b["pendientes"] == 0:
                break
        else:
            self.log("  ⚠ Los archivos de esta OC todavía no terminaron de subir: se revisa al final.")
            return
        faltan = []
        if debe.get("recibida") and not b["recibida"]:
            faltan.append("la recepción")
        if debe.get("factura") and b["nFacturas"] == 0:
            faltan.append("la factura")
        faltan += [f"la {n}" for n in debe.get("ncs", []) if n not in b["ncs"]]
        if debe.get("pagado") and b["pagado"] < debe["pagado"] - 1:
            faltan.append("el pago")
        if faltan:
            raise ErrorCarga(f"El ERP perdió {', '.join(faltan)} al guardar los archivos (se retoma la OC)")
        # Que la pantalla tenga los links: así el ERP ya no recarga todo durante la OC siguiente
        pendiente_local = ("id => { const o = ocById(id); return !!o && [...(o.remitos || []), ...(o.facturas || [])]"
                           ".some(x => x.archivoNombre && !x.archivoUrl); }")
        if self.page.evaluate(pendiente_local, oc_id):
            self.page.evaluate("syncFromSheet(true)")
            try:
                self.page.wait_for_function(f"id => !({pendiente_local})(id)", arg=oc_id, timeout=30000)
            except Exception:
                pass
        self.log(f"  Archivos subidos y OC completa en la base ({time.time() - t0:.0f} s).")

    # ---------- altas en maestros (formularios del ERP) ----------
    def alta_proveedor(self, nombre: str, razon: str, cuit: str, plazo: int):
        p = self.page
        if p.evaluate("n => PROVEEDORES.some(x => x.proveedor.toLowerCase() === n.toLowerCase())", nombre):
            return
        self._cerrar_drawer()
        p.evaluate("closeAll()")
        p.evaluate("openProv()")
        p.wait_for_selector("#ovProv.show")
        p.fill("#provNom", nombre)
        p.fill("#provRazon", razon)
        p.fill("#provCuit", cuit)
        p.fill("#provPlazo", str(plazo))
        p.locator('#ovProv button[onclick="saveProveedorUI()"]').click()
        try:
            p.wait_for_function("n => PROVEEDORES.some(x => x.proveedor === n)", arg=nombre, timeout=15000)
        except Exception:
            raise ErrorCarga(f"El ERP no dio de alta el proveedor {nombre}")
        self.log(f"  Alta de proveedor en el maestro: {nombre} (CUIT {cuit}, {plazo} días)")

    def alta_articulo(self, producto: str, categoria: str, unidad: str) -> str:
        """Da de alta el producto con el siguiente código numérico libre. Devuelve el código."""
        p = self.page
        existente = p.evaluate("n => (ARTICULOS.find(a => a.producto.toLowerCase() === n.toLowerCase()) || {}).codigo",
                               producto)
        if existente:
            return str(existente)
        codigo = p.evaluate("() => String(Math.max(0, ...ARTICULOS.map(a => parseInt(a.codigo, 10))"
                            ".filter(n => !isNaN(n))) + 1)")
        self._cerrar_drawer()
        p.evaluate("closeAll()")
        p.evaluate("openArt()")
        p.wait_for_selector("#ovArt.show")
        if categoria not in p.locator("#artCat").evaluate("s => [...s.options].map(o => o.value || o.text)"):
            p.evaluate("closeAll()")
            raise ErrorCarga(f"La categoría {categoria} no existe en el maestro de categorías")
        p.fill("#artCod", codigo)
        p.fill("#artProd", producto)
        p.select_option("#artCat", categoria)
        p.fill("#artUni", unidad)
        p.locator('#ovArt button[onclick="saveArticuloUI()"]').click()
        try:
            p.wait_for_function("n => ARTICULOS.some(a => a.producto === n)", arg=producto, timeout=15000)
        except Exception:
            raise ErrorCarga(f"El ERP no dio de alta el producto {producto}")
        self.log(f"  Alta de producto en el maestro: {producto} ({categoria}, {unidad}, código {codigo})")
        return codigo

    def existe_en_maestros(self, proveedores: list[str], productos: list[str]) -> list[str]:
        """Devuelve los que NO están (para revisar después de recargar desde la base)."""
        return self.page.evaluate("""([provs, prods]) => [
            ...provs.filter(n => !PROVEEDORES.some(x => x.proveedor === n)).map(n => 'proveedor ' + n),
            ...prods.filter(n => !ARTICULOS.some(a => a.producto === n)).map(n => 'producto ' + n)]""",
                                  [proveedores, productos])

    # ---------- pasos ----------
    def _crear_oc(self, mov, mp, neto: float) -> str:
        """mp["lineas"] (opcional): [{categoria, producto, unidad, cantidad, precio}]; si no, 1 × neto."""
        lineas = mp.get("lineas") or [{"categoria": mp["categoria"], "producto": mp["producto"],
                                       "unidad": "UNIDAD", "cantidad": 1, "precio": neto}]
        p = self.page
        self._cerrar_drawer()
        antes = set(p.evaluate("() => OCS.map(o => o.id)"))
        p.locator("div.pstep", has_text="ÓRDENES").first.click()
        p.get_by_role("button", name="Nueva OC").click()
        m = p.locator("#ovNew")
        m.locator("#nProv").fill(mp["proveedor"])
        m.locator("#nFecha").fill(mov.fecha.isoformat())
        if mov.centro in ("AJO", "NYMA", "TUYA", "CDC"):
            m.locator("#nCentro").select_option(mov.centro)
        else:
            raise ErrorCarga(f"Centro desconocido: {mov.centro}")
        for i, l in enumerate(lineas):
            if i:
                m.get_by_role("button", name="+ Agregar ítem").click()
                m.locator(f"#lpr{i}").wait_for(state="attached")
            cat = m.locator(f'select[onchange^="setLineCat({i},"]')
            if l["categoria"] not in cat.evaluate("s => [...s.options].map(o => o.value)"):
                raise ErrorCarga(f"La categoría {l['categoria']} no existe en el ERP"
                                 + (" (el Demo tiene un maestro reducido)" if self.demo else ""))
            cat.select_option(l["categoria"])
            if l["producto"] not in m.locator(f"#lpr{i}").evaluate("s => [...s.options].map(o => o.value)"):
                raise ErrorCarga(f"El producto {l['producto']} no existe en la categoría {l['categoria']}"
                                 + (" (el Demo tiene un maestro reducido)" if self.demo else ""))
            m.locator(f"#lpr{i}").select_option(l["producto"])
            unidades = m.locator(f"#lun{i}").evaluate("s => [...s.options].map(o => o.value)")
            m.locator(f"#lun{i}").select_option(l["unidad"] if l.get("unidad") in unidades else "UNIDAD")
            m.locator(f'input[oninput*="newLines[{i}].cantidadPedida"]').fill(_num(l["cantidad"]))
            m.locator(f"#lpu{i}").fill(_num(l["precio"]))
        malas = [l["producto"] for l in lineas if not (float(l["cantidad"] or 0) > 0 and float(l["precio"] or 0) > 0)]
        if malas:
            p.evaluate("closeAll()")
            raise ErrorCarga("Hay renglones con cantidad o precio en 0 (" + ", ".join(malas) + "): el ERP no emite "
                             "una OC así. Corregilos con doble clic en el ítem.")
        self.ultimo_aviso = ""
        m.get_by_role("button", name="Emitir OC").click()
        creada = False
        for _ in range(120):  # hasta 60 s, pero se corta apenas el ERP muestra un aviso
            creada = p.evaluate("([antes, prov]) => OCS.some(o => !antes.includes(o.id) && o.proveedor === prov)",
                                [list(antes), mp["proveedor"]])
            if creada or self.ultimo_aviso:
                break
            p.wait_for_timeout(500)
        if not creada:
            p.evaluate("closeAll()")  # que no quede abierta la ventana de Nueva OC para el intento siguiente
            # El ERP pregunta si ya hay una OC con exactamente los mismos productos, cantidades y precios
            # en los últimos 7 días. Se cancela siempre: puede ser la misma compra ya cargada a mano.
            aviso = re.search(r"Ya existe la OC (\S+) de (.+?) \((.*?)\)", self.ultimo_aviso or "")
            if aviso:
                e = ErrorCarga(f"Posible duplicado: el ERP avisa que ya existe la {aviso.group(1)} de "
                               f"{aviso.group(2)} ({aviso.group(3)}) con los mismos productos y precios. "
                               "No se emitió: revisá esa OC. "
                               + ("¿Es esta misma factura cargada a mano?" if mov.pestana == "FACTURA" else
                                  "En el Control queda como Dudoso con esa OC: si es otra compra, marcá "
                                  "«No es esa OC» y volvé a cargar."))
                e.gemela = next((o["id"] for o in self.leer_ocs() if o["numero"] == aviso.group(1)), None)
                raise e
            raise ErrorCarga("El ERP no creó la OC" + (f" (avisó: {self.ultimo_aviso})" if self.ultimo_aviso else ""))
        nuevas = [o for o in self.leer_ocs() if o["id"] not in antes and o["proveedor"] == mp["proveedor"]]
        return nuevas[-1]["id"]

    def _poner_nota(self, oc_id: str, mov):
        oc = self.leer_oc(oc_id)
        if control.es_de(oc["nota"], mov.id):
            return
        tag = control.etiqueta(mov.id)
        self._abrir_oc(oc_id)
        # Solo esto (si la OC ya tenía una nota escrita a mano, se conserva arriba)
        texto = control.nota(mov.id, (self.cfg.get("usuario_erp") or "").strip().upper())
        nota = (oc["nota"] + "\n" + texto).strip()
        self.page.fill("#ocNota", nota)
        self._boton_drawer("Guardar nota")
        self._esperar(oc_id, f"(o.nota || '').includes({tag!r})", "la nota", texto_nota=tag)

    def _recepcion(self, oc_id: str, mov, archivo: Path):
        self._abrir_oc(oc_id)
        self._ver_paso("#recFecha", oc_id, 2)
        p = self.page
        p.fill("#recFecha", mov.fecha.isoformat())
        p.fill("#recResp", config.responsable(self.cfg))
        # Lo que falta recibir de cada línea (si hay un remito vacío previo, la casilla puede venir en 0)
        pendientes = p.evaluate("id => ocById(id).lineas.map(l => Math.max(0, (Number(l.cantidadPedida) || 0)"
                                " - (Number(l.cantidadRecibida) || 0)))", oc_id)
        for i, cant in enumerate(pendientes):
            if p.locator(f"#rec{i}").count():
                p.fill(f"#rec{i}", _num(cant))
        p.set_input_files("#remFile", str(archivo))
        # El botón dice "Confirmar recepción" o "Agregar entrega" según haya remitos previos
        p.locator('.drawer.show button[onclick^="addRemito"]').first.click()
        self._esperar(oc_id, "o.lineas.every(l => (Number(l.cantidadRecibida) || 0) >= (Number(l.cantidadPedida) || 0))",
                      "la recepción", confirmar=False)
        self._esperar_archivo_en_base(oc_id, "la recepción", lambda b: b["recibida"])

    def recepcionar(self, oc_id: str, objetivo: list[float], fecha: str, archivo: Path, lote: str = "",
                    avance=None) -> dict:
        """Recepción (total o parcial) de una OC que ya está en el ERP, desde la pantalla de recepciones.

        objetivo: cuánto tiene que quedar recibido en total de cada línea (lo que ya había + esta entrega).
        Se recibe solo lo que falta para llegar: si un intento anterior quedó a medias, no se recibe dos veces.
        """
        oc = self.leer_oc(oc_id)
        if not oc:
            raise ErrorCarga("La OC ya no está en el ERP (¿se borró?).")
        if oc["estado"] not in ("Emitida", "Recibida"):
            raise ErrorCarga(f"La OC {oc['numero']} está «{oc['estado']}»: el ERP ya no acepta recepciones.")
        actuales = [l["recibida"] for l in oc["lineas"]]
        if len(objetivo) != len(actuales):
            raise ErrorCarga(f"La OC {oc['numero']} cambió sus renglones: volvé a armar esta recepción.")
        entrega = [round(max(0.0, o - a), 4) for o, a in zip(objetivo, actuales)]
        if not any(entrega):
            self.log(f"  La {oc['numero']} ya tenía recibido todo esto.")
            return oc
        if not archivo.exists():
            raise ErrorCarga(f"No existe el archivo del remito: {archivo}")
        avance and avance("recepción")
        self._abrir_oc(oc_id)
        self._ver_paso("#recFecha", oc_id, 2)
        p = self.page
        p.fill("#recFecha", fecha)
        p.fill("#recResp", config.responsable(self.cfg))
        if lote and p.locator("#recLote").count():
            p.fill("#recLote", lote)
        for i, cant in enumerate(entrega):
            p.fill(f"#rec{i}", _num(cant))
        p.set_input_files("#remFile", str(archivo))
        antes = set(p.evaluate("id => (ocById(id).remitos || []).map(r => r.id)", oc_id))
        p.locator('.drawer.show button[onclick^="addRemito"]').first.click()
        meta = [round(a + c - 0.001, 4) for a, c in zip(actuales, entrega)]
        self._esperar(oc_id, f"{meta}.every((m, i) => (Number((o.lineas[i] || {{}}).cantidadRecibida) || 0) >= m)",
                      "la recepción", confirmar=False)
        rem_id = next((r for r in p.evaluate("id => (ocById(id).remitos || []).map(r => r.id)", oc_id)
                       if r not in antes), "")
        avance and avance("guardando el remito")
        link = self._esperar_remito(oc_id, rem_id, meta, archivo, avance)
        self._cerrar_drawer()
        oc = self.leer_oc(oc_id)
        oc["remito_id"], oc["remito_sin_link"] = rem_id, not link
        return oc

    def _esperar_remito(self, oc_id: str, rem_id: str, meta: list[float], archivo: Path, avance=None) -> bool:
        """Espera que la recepción esté en la base y que su remito tenga el link al archivo (~40 s).

        Si la recepción no aparece, le pide al ERP que reenvíe la OC. Si está pero sin link (la subida del archivo
        y el guardado de la OC se cruzaron y uno pisó al otro), reenvía solo el archivo y espera otro tanto.
        Devuelve si el remito quedó con su link (la recepción, si no está en la base, es un error)."""
        if self.demo:
            return True
        reenviado_oc = reenviado_archivo = False
        t0 = time.time()
        while True:
            espera_hasta = time.time() + 40
            b = {}
            for pausa in self._pausas(40):
                time.sleep(pausa)
                try:
                    b = self.page.evaluate(JS_ARCHIVO_EN_BASE, [oc_id, rem_id])
                except Exception:
                    b = {"ok": False}
                if b.get("ok") is None:
                    return True  # el servidor no deja consultar: queda para la verificación final
                recibida = b.get("ok") and all(r >= m for r, m in zip(b.get("recibidas", []), meta))
                if recibida and (b.get("link") or not rem_id):
                    self._tiempo("la recepción con su remito", t0)
                    return True
                if time.time() > espera_hasta:
                    break
            recibida = b.get("ok") and all(r >= m for r, m in zip(b.get("recibidas", []), meta))
            if not recibida:
                if reenviado_oc:
                    raise ErrorCarga("El ERP no guardó la recepción en la base")
                self.log("  ⚠ La recepción todavía no está en la base. Reenviando la OC…")
                self.page.evaluate("id => pushOC(ocById(id))", oc_id)
                reenviado_oc = True
                continue
            if reenviado_archivo or not rem_id:
                self.log("  ⚠ La recepción quedó, pero el remito no se guardó en Drive. Reenvialo desde la lista.")
                return False
            self.log("  ⚠ El remito no quedó guardado: se vuelve a mandar el archivo…")
            avance and avance("reenviando el remito")
            self.reenviar_archivo(oc_id, rem_id, archivo, esperar=False)
            reenviado_archivo = True

    def reenviar_archivo(self, oc_id: str, item_id: str, archivo: Path, esperar=True) -> bool:
        """Vuelve a mandar el archivo de un remito (o comprobante) que quedó sin link. Devuelve si quedó."""
        es_remito = not item_id or item_id.startswith("r")
        campo, accion, paso = ("remFile", "uploadRemito", 2) if es_remito else ("facFile", "uploadInvoice", 3)
        self._abrir_oc(oc_id)
        if not self.page.locator(f"#{campo}").count():
            self._ver_paso(f"#{campo}", oc_id, paso)
        self.page.set_input_files(f"#{campo}", str(archivo))
        if not self.page.evaluate(JS_REENVIAR, [oc_id, accion, item_id, campo]):
            raise ErrorCarga("No se pudo volver a mandar el archivo.")
        if not esperar or self.demo:
            return True
        for pausa in self._pausas(60):
            time.sleep(pausa)
            b = self.page.evaluate(JS_ARCHIVO_EN_BASE, [oc_id, item_id])
            if b.get("ok") is None or b.get("link"):
                self._cerrar_drawer()
                return True
        self._cerrar_drawer()
        return False

    def remitos_sin_link(self, oc_id: str, nombre: str = "") -> list[str]:
        """Ids de los remitos de la OC que figuran con archivo pero sin link (si nombre, solo los de ese archivo)."""
        return self.page.evaluate("""([id, nombre]) => (ocById(id).remitos || [])
            .filter(r => r.archivoNombre && !r.archivoUrl && (!nombre || r.archivoNombre === nombre))
            .map(r => r.id)""", [oc_id, nombre])

    def _factura(self, oc_id: str, mov, fac: dict, vencimiento: str, archivo: Path):
        self.ultimo_aviso = ""
        self._abrir_oc(oc_id)
        self._ver_paso("#facBtn", oc_id, 3)
        p = self.page
        p.select_option("#facTipo", "factura")
        p.fill("#facNum", fac["numero"])
        p.fill("#facFecha", mov.fecha.isoformat())
        p.fill("#facVto", vencimiento)
        p.fill("#facNeto", _num(fac["neto"]))
        p.select_option("#facIVARate", {0.21: "0.21", 0.105: "0.105"}.get(fac["alicuota"], "0"))
        p.fill("#facIVA", _num(fac["iva"]))
        p.fill("#facOtros", _num(fac["otros"]))
        p.press("#facOtros", "Tab")
        p.set_input_files("#facFile", str(archivo))
        # Sin límite de tiempo: si el ERP pregunta algo, el clic espera a que el usuario conteste en FacturasIA
        p.click("#facBtn", timeout=0)
        p.wait_for_timeout(500)
        if "supera lo recibido" in (self.ultimo_aviso or ""):
            # Elegiste no registrarla (o no se pudo preguntar): reintentar no sirve, hay que revisar la OC
            raise ErrorCarga("la factura supera lo recibido y no se registró: revisá la recepción de la OC "
                             f"o los importes (el ERP avisó: {self.ultimo_aviso.splitlines()[0]})")
        self._esperar(oc_id, "(o.facturas || []).some(f => f.tipo !== 'nc')", "la factura", confirmar=False)
        self._esperar_archivo_en_base(oc_id, "la factura", lambda b: b["nFacturas"] > 0)

    def _nota_credito(self, oc_id: str, nc: dict):
        """Paso 3 del ERP con tipo 'Nota de crédito (resta)': mismos campos que la factura, sin vencimiento.
        Los importes van en positivo; el ERP los guarda en negativo."""
        archivo = Path(nc["archivo"])
        if not archivo.exists():
            raise ErrorCarga(f"No existe el archivo de la nota de crédito: {archivo}")
        self._abrir_oc(oc_id)
        self._ver_paso("#facBtn", oc_id, 3)
        p = self.page
        p.select_option("#facTipo", "nc")
        p.wait_for_selector("#facVtoWrap", state="hidden")
        p.fill("#facNum", nc["numero"])
        p.fill("#facFecha", nc["fecha"])
        p.fill("#facNeto", _num(nc["neto"]))
        p.select_option("#facIVARate", {0.21: "0.21", 0.105: "0.105"}.get(nc["alicuota"], "0"))
        p.fill("#facIVA", _num(nc["iva"]))
        p.fill("#facOtros", _num(nc["otros"]))
        p.press("#facOtros", "Tab")
        p.set_input_files("#facFile", str(archivo))
        p.click("#facBtn")
        cond = f"(o.facturas || []).some(f => f.tipo === 'nc' && f.numero === {nc['numero']!r})"
        self._esperar(oc_id, cond, "la nota de crédito", confirmar=False)
        self._esperar_archivo_en_base(oc_id, "la nota de crédito", lambda b: nc["numero"] in b["ncs"])

    def cargar_nc(self, oc_id: str, nc: dict, avance) -> dict:
        """Agrega una nota de crédito a una OC que ya existe. Si ya la tiene, no hace nada."""
        oc = self.leer_oc(oc_id)
        if not oc:
            raise ErrorCarga("la OC no está en el ERP")
        if nc["numero"] in oc["ncs"]:
            self.log(f"  La OC {oc['numero']} ya tiene la {nc['numero']}.")
            return oc
        if oc["estado"] not in ("Recibida", "Facturada"):
            # El ERP solo muestra el formulario de comprobantes hasta que se registra el pago
            raise ErrorCarga(f"la OC {oc['numero']} está «{oc['estado']}»: el ERP solo deja agregar notas de "
                             "crédito a OC Recibidas o Facturadas (sin pago registrado)")
        avance("nota de crédito")
        self._nota_credito(oc_id, nc)
        self._cerrar_drawer()
        return self.leer_oc(oc_id)

    def verificar_nc(self, oc_id: str, numero: str) -> tuple[bool, str]:
        oc = self.leer_oc(oc_id)
        if not oc:
            return False, "no se encontró la OC en el ERP"
        if numero not in oc["ncs"]:
            return False, f"OC {oc['numero']}: falta la {numero}"
        return True, f"OC {oc['numero']} · {numero}"

    def _pago(self, oc_id: str, pago: dict, monto: float):
        self._abrir_oc(oc_id)
        self._ver_paso("#payMedio", oc_id, 4)
        p = self.page
        p.fill("#payOrdenFecha", pago["fecha"])
        p.fill("#payFechaEst", pago["fecha"])
        p.select_option("#payMedio", pago["medio"])
        p.fill("#payMonto", _num(monto))
        p.fill("#payNroOp", pago.get("nro", ""))
        self._boton_drawer("Registrar orden de pago")
        self._esperar(oc_id, f"(o.pagos || []).reduce((s, x) => s + (Number(x.monto) || 0), 0) >= {monto - 1}",
                      "el pago")

    # ---------- carga completa ----------
    def cargar(self, mov, mp: dict, comp: dict | None, archivo_sin_factura: Path, registro, avance,
               pago: dict | None = None, pendientes=None) -> dict:
        """Hace (o completa) Orden -> Recepción -> Factura -> Pago. Devuelve la OC final.

        pago: {medio, nro, fecha (iso), registrar, hasta}. Por defecto, efectivo en la fecha del gasto.
        hasta: "orden" o "recepcion" para cortar en ese paso (una carga posterior hasta más adelante
        completa la misma OC). Sin "hasta", la carga es completa.
        """
        pago = pago or {"medio": "Efectivo", "nro": "", "fecha": mov.fecha.isoformat(), "registrar": True}
        fac = importes_factura(mov.importe, comp)
        vencimiento = (comp or {}).get("vencimiento") or mov.fecha.isoformat()
        archivo = Path(comp["archivo"]) if comp and comp.get("archivo") else archivo_sin_factura
        if not archivo.exists():
            raise ErrorCarga(f"No existe el archivo a adjuntar: {archivo}")

        oc = self.buscar_por_etiqueta(mov.id)
        reg = registro.get(mov.id)
        if not oc and mp.get("oc_id"):
            # OC a medias que el control asoció a este gasto (vinculada a mano o cargada sin etiqueta)
            oc = next((o for o in self.leer_ocs() if o["id"] == mp["oc_id"]), None)
            if not oc:
                raise ErrorCarga("La OC a completar ya no está en el ERP: apretá Actualizar.")
        if not oc and reg.get("creando_ts"):
            # Se cortó entre "Emitir OC" y guardar la nota: buscar la OC huérfana
            # (el id interno del ERP es 'OC' + milisegundos de creación, con el reloj de esta misma PC:
            # tiene que ser posterior a cuando se apretó Emitir). Nunca una que el usuario dijo que es
            # otra compra ni la que el ERP marcó como igual.
            descartadas = set(reg.get("rechazadas", [])) | {reg.get("gemela")}
            for o in self.leer_ocs():
                try:
                    creada = int(o["id"][2:])
                except ValueError:
                    continue
                if (creada >= reg["creando_ts"] - 2000 and o["id"] not in descartadas
                        and o["proveedor"] == mp["proveedor"]
                        and abs(o["total"] - fac["neto"]) < 1 and not control.de_autocarga(o["nota"])):
                    oc = o
                    self.log(f"  Se encontró la OC {o['numero']} creada en un intento anterior.")
                    break
        if not oc:
            avance("creando OC")
            registro.set(mov.id, estado="creando", creando_ts=int(time.time() * 1000))
            # OC iguales que son otra compra: si el ERP avisa por alguna de estas, se emite igual
            rechazadas = set(reg.get("rechazadas", []))
            self.gemelas_ok = {}
            for o in self.leer_ocs():
                if o["id"] in rechazadas:
                    self.gemelas_ok[o["numero"]] = "marcaste «No es esa OC»"
                elif control.de_autocarga(o["nota"]):
                    self.gemelas_ok[o["numero"]] = "ya está cargada para otro gasto"
            try:
                oc_id = self._crear_oc(mov, mp, fac["neto"])
            except ErrorCarga as e:
                if getattr(e, "gemela", None):
                    # No se emitió nada (no hay huérfana que buscar) y el Control la muestra como Dudoso
                    registro.set(mov.id, gemela=e.gemela, creando_ts=0)
                raise
            finally:
                self.gemelas_ok = {}
        else:
            oc_id = oc["id"]
            self.log(f"  Retomando la OC {oc['numero']} (ya existía).")
        self._poner_nota(oc_id, mov)
        oc = self.leer_oc(oc_id)
        registro.set(mov.id, estado="oc_creada", oc_id=oc_id, oc_numero=oc["numero"])
        if pago.get("hasta") in ("orden", "recepcion") and (comp or {}).get("ncs") and pendientes is not None:
            # Las NC necesitan la factura en la OC: quedan guardadas y se agregan al cargar la factura
            n = pendientes.guardar(oc_id, oc["numero"], mp.get("proveedor", ""), comp["ncs"], mov.id)
            if n:
                self.log(f"  {', '.join(n)}: queda guardada para la OC {oc['numero']}; "
                         "se agrega cuando se cargue la factura.")
        if pago.get("hasta") == "orden":
            self._cerrar_drawer()
            return oc

        if not oc["recibida"]:
            # Se decide por cantidades (como el ERP): un remito vacío no cuenta como recepción
            avance("recepción")
            self._recepcion(oc_id, mov, archivo)
            registro.set(mov.id, estado="recibida")
        if pago.get("hasta") == "recepcion":
            self._cerrar_drawer()
            self._terminar_subidas(oc_id, {"recibida": True})
            return self.leer_oc(oc_id)
        if self.leer_oc(oc_id)["nFacturas"] == 0:
            avance("factura")
            self._factura(oc_id, mov, fac, vencimiento, archivo)
            registro.set(mov.id, estado="facturada")
        # NC guardadas para esta OC (se cargaron antes de que tuviera la factura): van con esta factura
        if pendientes is not None and comp is not None:
            ya = {nc["numero"] for nc in comp.get("ncs", [])}
            extra = [nc for nc in pendientes.de(oc_id) if nc["numero"] not in ya]
            if extra:
                comp["ncs"] = list(comp.get("ncs", [])) + extra  # así también se descuentan del pago y se verifican
                self.log(f"  Se agregan las NC que estaban esperando esta OC: {', '.join(n['numero'] for n in extra)}")
        # Notas de crédito que vienen con la factura: antes del pago (después el ERP ya no las acepta)
        for nc in (comp or {}).get("ncs", []):
            if nc["numero"] not in self.leer_oc(oc_id)["ncs"]:
                avance("nota de crédito")
                self._nota_credito(oc_id, nc)
                registro.set(mov.id, estado="nc_" + nc["numero"])
            if pendientes is not None:
                pendientes.quitar(oc_id, nc["numero"])
        oc = self.leer_oc(oc_id)
        pagado = sum(x["monto"] for x in oc["pagos"])
        a_pagar = total_a_pagar(fac, comp)
        if pago["registrar"] and pagado < a_pagar - 1:
            avance("pago")
            self._pago(oc_id, pago, round(a_pagar - pagado, 2))
        self._cerrar_drawer()
        self._terminar_subidas(oc_id, {"recibida": True, "factura": True,
                                       "ncs": [nc["numero"] for nc in (comp or {}).get("ncs", [])],
                                       "pagado": a_pagar if pago["registrar"] else 0})
        oc = self.leer_oc(oc_id)
        registro.set(mov.id, estado="pagada" if pago["registrar"] else "facturada", oc_numero=oc["numero"])
        return oc

    def verificar(self, mov, monto: float, ncs: list[str] = (), hasta: str = "") -> tuple[bool, str]:
        """Revisa en el ERP (después de recargar desde la base) que la carga esté completa.

        monto: lo que debe estar pagado (0 si no se registró pago). ncs: notas de crédito que debe tener.
        hasta: "orden" (alcanza con que la OC exista) o "recepcion" (la OC tiene que estar recibida)."""
        oc = self.buscar_por_etiqueta(mov.id)
        if not oc:
            return False, "no se encontró la OC en el ERP"
        if hasta == "orden":
            return True, f"OC {oc['numero']} (solo orden)"
        faltan = []
        if not oc["recibida"]:
            faltan.append("recepción")
        if hasta == "recepcion":
            return (False, f"OC {oc['numero']}: falta recepción") if faltan else (
                True, f"OC {oc['numero']} (hasta recepción)")
        if oc["nFacturas"] == 0:
            faltan.append("factura")
        faltan += [n for n in ncs if n not in oc["ncs"]]
        pagado = sum(p["monto"] for p in oc["pagos"])
        if abs(pagado - monto) > 1:
            faltan.append(f"pago (pagado ${pagado:,.0f} de ${monto:,.0f})")
        if faltan:
            return False, f"OC {oc['numero']}: falta " + ", ".join(faltan)
        return True, f"OC {oc['numero']}"
