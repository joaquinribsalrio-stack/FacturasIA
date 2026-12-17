"""Hilo dueño del navegador: todo lo que toca el ERP corre acá, de a un pedido por vez.

La ventana le manda pedidos (nombre, args) por una cola y recibe los resultados por otra (app.eventos).
"""
import queue
import threading
import time
import traceback
from datetime import date, datetime
from pathlib import Path

from .config import CARPETA_LOGS
from .erp import ERP, ErrorCarga
from .estado import importes_factura, total_a_pagar
from .util import pesos


def pasos_de(pago: dict, comp: dict) -> int:
    """Cuántos pasos del ERP lleva una factura según hasta dónde se carga (para la barra de progreso)."""
    hasta = pago.get("hasta", "")
    if hasta in ("orden", "recepcion"):
        return {"orden": 1, "recepcion": 2}[hasta]
    return 3 + len(comp.get("ncs", [])) + (1 if pago.get("registrar") else 0)


class Progreso:
    """Cuenta los pasos hechos de una carga y se los manda a la ventana (barra de progreso y tiempo estimado)."""

    def __init__(self, eventos):
        self.eventos, self.total, self.hechos, self.por_item = eventos, 0, 0, {}

    def sumar(self, n: int, texto=""):
        self.total += n
        self._emitir(texto)

    def plan(self, mid: str, n: int):
        """La factura mid lleva n pasos (si se vuelve a cargar, se planifica de nuevo)."""
        self.por_item[mid] = [0, n]
        self.total += n

    def paso(self, mid: str, texto: str):
        c = self.por_item.get(mid)
        if c and c[0] < c[1]:
            c[0] += 1
            self.hechos += 1
        self._emitir(texto)

    def completar(self, mid: str, texto=""):
        """Terminó (bien o mal) la factura: cuenta los pasos que no hizo (ej. retomó una OC ya avanzada)."""
        c = self.por_item.get(mid)
        if c:
            self.hechos += c[1] - c[0]
            c[0] = c[1]
        self._emitir(texto)

    def avanzar(self, n=1, texto=""):
        self.hechos += n
        self._emitir(texto)

    def _emitir(self, texto):
        self.eventos.put(("progreso", (min(self.hechos, self.total), self.total, texto)))


class Trabajador(threading.Thread):
    def __init__(self, app):
        super().__init__(daemon=True)
        self.app = app
        self.pedidos = queue.Queue()
        self.erp: ERP | None = None

    def log(self, msg):
        self.app.eventos.put(("log", msg))

    def run(self):
        while True:
            nombre, args = self.pedidos.get()
            if nombre == "salir":
                if self.erp:
                    self.erp.cerrar()
                return
            try:
                getattr(self, nombre)(*args)
            except Exception as e:
                self.log(f"❌ Error: {e}")
                self._log_archivo(traceback.format_exc())
                if self.erp:
                    self.erp.cerrar()
                    self.erp = None
            finally:
                self.app.eventos.put(("listo", None))

    def _log_archivo(self, texto):
        CARPETA_LOGS.mkdir(exist_ok=True)
        with open(CARPETA_LOGS / f"{date.today():%Y-%m-%d}.log", "a", encoding="utf-8") as f:
            f.write(f"\n[{datetime.now():%H:%M:%S}]\n{texto}\n")

    def _reiniciar(self):
        if self.erp:
            self.erp.cerrar()
            self.erp = None

    def _sesion(self, demo: bool) -> ERP:
        if self.erp and self.erp.demo != demo:
            self.erp.cerrar()
            self.erp = None
        if not self.erp:
            self.log("Abriendo el ERP…")
            self.erp = ERP(self.app.cfg, demo, self.log)
            self.erp.preguntar = self._preguntar
            self.erp.abrir()
        return self.erp

    def _preguntar(self, texto: str) -> bool:
        """Muestra en la ventana una pregunta del ERP y espera lo que elija el usuario (10 min; si no, no)."""
        listo, respuesta = threading.Event(), {}
        self.app.eventos.put(("pregunta", (texto, listo, respuesta)))
        listo.wait(600)
        return bool(respuesta.get("si"))

    # ---------- datos del ERP ----------
    def conectar(self, demo):
        """Ingresa al ERP y trae proveedores, productos y OC. Si no puede, avisa a la ventana."""
        try:
            erp = self._sesion(demo)
            erp.recargar()
            ocs = erp.leer_ocs()
            maestros = erp.leer_maestros()
        except Exception as e:
            self._log_archivo(traceback.format_exc())
            self._reiniciar()
            self.app.eventos.put(("sin_conexion", str(e)))
            return
        # Las librerías de PDF e imágenes tardan en cargarse la primera vez y mientras tanto la ventana no
        # responde: se cargan ahora (todavía se ve «Conectando…») y no cuando se agrega la primera factura.
        try:
            import cv2, numpy, pdfplumber, pypdfium2, rapidfuzz  # noqa: E401, F401
            from PIL import Image, ImageOps  # noqa: F401
            from . import ocr  # noqa: F401
        except ImportError:
            pass
        # Hay proveedores usados en OC que no están en el maestro
        maestros["proveedores"] = sorted(set(maestros["proveedores"]) | {o["proveedor"] for o in ocs if o["proveedor"]})
        self.log(f"Conectado: {len(maestros['proveedores'])} proveedores, {len(maestros['articulos'])} productos "
                 f"y {len(ocs)} OC.")
        self.app.eventos.put(("datos", (ocs, maestros)))

    # ---------- carga ----------
    def _cargar_uno(self, erp, item, registro, demo, prog: Progreso) -> bool:
        mov, mp, comp, pago = item
        self.app.eventos.put(("fila", (mov.id, "⏳ cargando…")))
        prog.avanzar(0, f"{mov.concepto}: empezando…")

        def avance(paso):
            self.app.eventos.put(("fila", (mov.id, f"⏳ {paso}…")))
            prog.paso(mov.id, f"{mov.concepto}: {paso}")

        for intento in (1, 2, 3):
            try:
                oc = erp.cargar(mov, mp, comp, Path(comp["archivo"]), registro, avance, pago, self.app.pendientes)
                self.log(f"✔ {mov.concepto} {pesos(mov.importe)} → {oc['numero']}")
                self.app.eventos.put(("fila", (mov.id, "cargada, falta verificar…")))
                prog.completar(mov.id, f"{mov.concepto}: lista")
                return True
            except Exception as e:
                ruta = erp._captura(f"error_{mov.id}")
                self._log_archivo(traceback.format_exc())
                registro.set(mov.id, estado="error", error=str(e))
                self.log(f"  Intento {intento} falló ({e}). Captura: {ruta.name}")
                if demo or isinstance(e, ErrorCarga) and ("no existe" in str(e) or "Posible duplicado" in str(e) or "en 0" in str(e)
                                                          or "supera lo recibido" in str(e)):
                    break  # un dato inexistente o un duplicado no se arreglan reintentando
                erp.recargar()
        self.app.eventos.put(("fila", (mov.id, "❌ " + (registro.get(mov.id).get("error") or "error (ver registro)"))))
        prog.completar(mov.id, f"{mov.concepto}: falló")
        return False

    def cargar(self, items, demo, registro, extra="", prog: Progreso | None = None):
        """items: (mov, mapeo, comprobante, pago).

        Después de cargar todo, recarga el ERP desde la base y revisa cada OC. Lo que no
        quedó guardado se vuelve a cargar (retomando la misma OC) hasta 2 rondas más.
        """
        erp = self._sesion(demo)
        if prog is None:
            prog = Progreso(self.app.eventos)
            for mov, _mp, comp, pago in items:
                prog.plan(mov.id, pasos_de(pago, comp))
            prog.sumar(len(items))  # la verificación final de cada una
        pendientes = [it for it in items if self._cargar_uno(erp, it, registro, demo, prog)]
        prog.sumar(0, "Verificando en la base del ERP…")
        fallidos = [it for it in items if it not in pendientes]
        verificados = []
        for ronda in (1, 2, 3):
            if not pendientes:
                break
            self.log(f"Verificando en la base del ERP (control {ronda})…")
            if not demo:
                time.sleep(2)  # margen para guardados en segundo plano (cada paso ya se confirmó en la base)
            erp.recargar()
            no_quedaron = []
            for it in pendientes:
                mov, _mp, comp, pago = it
                fac = importes_factura(mov.importe, comp)
                debe_pagado = max(0.0, total_a_pagar(fac, comp)) if pago["registrar"] else 0
                ok, msg = erp.verificar(mov, debe_pagado, [nc["numero"] for nc in comp.get("ncs", [])],
                                        pago.get("hasta", ""))
                registro.set(mov.id, estado="verificada" if ok else "error", error="" if ok else msg)
                self.app.eventos.put(("fila", (mov.id, ("✅ " if ok else "❌ ") + msg)))
                prog.avanzar(1, f"Verificado: {mov.concepto}")
                if ok:
                    verificados.append(it)
                else:
                    self.log(f"❌ {mov.concepto}: no quedó bien cargada ({msg}).")
                    no_quedaron.append(it)
            if no_quedaron and ronda < 3:
                self.log(f"Se vuelven a cargar {len(no_quedaron)} que no quedaron guardadas…")
                for mov, _mp, comp, pago in no_quedaron:
                    prog.plan(mov.id, pasos_de(pago, comp) + 1)  # vuelve a cargar y a verificar
                prog.sumar(0)
                recargados = [it for it in no_quedaron if self._cargar_uno(erp, it, registro, demo, prog)]
                fallidos += [it for it in no_quedaron if it not in recargados]
                no_quedaron = recargados
            pendientes = no_quedaron
        fallidos += pendientes
        self.log("Carga terminada.")
        resumen = f"✅ {len(verificados)} cargada(s) y verificada(s) en la base del ERP."
        if fallidos:
            resumen += f"\n\n❌ {len(fallidos)} NO quedaron cargadas:\n" + "\n".join(
                f"• {m.concepto} {pesos(m.importe)}: {registro.get(m.id).get('error', '')}" for m, *_ in fallidos)
            resumen += "\n\nRevisalas en el ERP. Al volver a cargarlas se retoma la misma OC, sin duplicar."
        if extra:
            resumen += "\n\n" + extra
        self.app.eventos.put(("resumen", (resumen, bool(fallidos) or "❌" in extra)))
        self.app.eventos.put(("recalcular", erp.leer_ocs()))

    def _notas_credito(self, tareas, demo, registro, prog: Progreso) -> str:
        """Notas de crédito para OC que ya existen. Cada una se verifica en la base. Devuelve el resumen."""
        erp = self._sesion(demo)
        renglones = []
        for t in tareas:
            mid, nc, oc_id = t["mov"].id, t["nc"], t["oc_id"]
            avance = lambda paso: self.app.eventos.put(("fila", (mid, f"⏳ {paso}…")))  # noqa: E731
            prog.avanzar(0, f"Nota de crédito {nc['numero']}…")
            ok, msg = False, ""
            oc = erp.leer_oc(oc_id)
            if oc and not oc["pagos"] and oc["estado"] not in ("Recibida", "Facturada"):
                # La OC todavía no tiene recepción ni factura: la NC queda guardada y se agrega con la factura
                self.app.pendientes.guardar(oc_id, oc["numero"], oc["proveedor"], [nc], mid)
                msg = (f"guardada para la OC {oc['numero']}: se agrega sola cuando se le cargue la factura "
                       f"(la OC está «{oc['estado']}»)")
                registro.set(mid, estado="nc_pendiente", oc_id=oc_id, error="")
                self.app.eventos.put(("fila", (mid, "✅ " + msg[0].upper() + msg[1:])))
                renglones.append(f"🕓 {nc['numero']} {pesos(nc['total'])}: {msg}")
                prog.avanzar(1)
                continue
            for intento in (1, 2, 3):
                try:
                    erp.cargar_nc(oc_id, nc, avance)
                    if not demo:
                        time.sleep(2)
                    erp.recargar()
                    ok, msg = erp.verificar_nc(oc_id, nc["numero"])
                except Exception as e:
                    ruta = erp._captura(f"error_{mid}")
                    self._log_archivo(traceback.format_exc())
                    msg = str(e)
                    self.log(f"  Intento {intento} falló ({e}). Captura: {ruta.name}")
                    if demo or "solo deja agregar" in msg:
                        break  # no se arregla reintentando
                    erp.recargar()
                    continue
                if ok or demo:
                    break
            registro.set(mid, estado="verificada" if ok else "error", oc_id=oc_id, error="" if ok else msg)
            if ok:
                self.app.pendientes.quitar(oc_id, nc["numero"])
            self.app.eventos.put(("fila", (mid, ("✅ " if ok else "❌ ") + msg)))
            prog.avanzar(1)
            renglones.append(("✅ " if ok else "❌ ") + f"{nc['numero']} {pesos(nc['total'])}: {msg}")
        return "Notas de crédito a OC existentes:\n" + "\n".join(renglones) if renglones else ""

    def facturas(self, tareas, demo, registro):
        """Primero las altas en el maestro, después la carga (con verificación).

        Las tareas con "oc_id" son notas de crédito para una OC que ya está en el ERP."""
        # Todo el plan de pasos de entrada, así la barra de progreso sabe el total desde el principio
        prog = Progreso(self.app.eventos)
        ncs_sueltas = [t for t in tareas if t.get("oc_id")]
        tareas = [t for t in tareas if not t.get("oc_id")]
        prog.sumar(len(ncs_sueltas) + sum(bool(t["alta_prov"]) + len(t["altas_prod"]) for t in tareas))
        for t in tareas:
            prog.plan(t["mov"].id, pasos_de(t["pago"], t["comp"]))
        prog.sumar(len(tareas), "Abriendo el ERP…")  # la verificación final de cada una
        erp = self._sesion(demo)
        extra = self._notas_credito(ncs_sueltas, demo, registro, prog)
        items = []
        for t in tareas:
            mov = t["mov"]
            try:
                if t["alta_prov"]:
                    prog.avanzar(0, f"Alta del proveedor {t['alta_prov']['nombre']}…")
                    erp.alta_proveedor(**t["alta_prov"])
                    prog.avanzar(1)
                for a in t["altas_prod"]:
                    prog.avanzar(0, f"Alta del producto {a['producto']}…")
                    erp.alta_articulo(**a)
                    prog.avanzar(1)
                items.append((mov, t["mp"], t["comp"], t["pago"]))
            except Exception as e:
                self._log_archivo(traceback.format_exc())
                self.log(f"❌ {mov.concepto}: no se pudo dar de alta en el maestro ({e}).")
                self.app.eventos.put(("fila", (mov.id, f"❌ alta en maestro: {e}")))
                prog.completar(mov.id)
                prog.avanzar(1)  # no se va a verificar
        if items:
            self.cargar(items, demo, registro, extra, prog)
        elif extra:
            self.app.eventos.put(("resumen", (extra, "❌" in extra)))
            self.app.eventos.put(("recalcular", erp.leer_ocs()))
        provs = [t["alta_prov"]["nombre"] for t in tareas if t["alta_prov"]]
        prods = [a["producto"] for t in tareas for a in t["altas_prod"]]
        if provs or prods:
            faltan = erp.existe_en_maestros(provs, prods)
            if faltan:
                self.log("⚠ No quedaron en el maestro: " + ", ".join(faltan) + ". Revisalos en Maestros.")

    # ---------- recepciones (pantalla «Recepciones») ----------
    def recepciones(self, lista: list[dict], demo: bool):
        """Recepciona una por una las de la lista y después revisa en la base que hayan quedado.

        Cada item: {id, oc_id, numero, proveedor, objetivo (recibido total por línea), fecha, archivo, lote}.
        Avisa a la ventana con ("recepcion", (id, texto)) y con la barra de progreso.
        """
        prog = Progreso(self.app.eventos)
        for it in lista:
            prog.plan(it["id"], 2)
        prog.sumar(len(lista), "Abriendo el ERP…")  # la verificación final de cada una
        erp = self._sesion(demo)
        hechas, fallidas = [], []
        for it in lista:
            texto = f"{it['numero']} {it['proveedor']}"

            def avance(paso, it=it, texto=texto):
                self.app.eventos.put(("recepcion", (it["id"], f"⏳ {paso}…")))
                prog.paso(it["id"], f"{texto}: {paso}")

            for intento in (1, 2, 3):
                try:
                    oc = erp.recepcionar(it["oc_id"], it["objetivo"], it["fecha"], Path(it["archivo"]),
                                         it.get("lote", ""), avance)
                    it["remito_sin_link"], it["remito_id"] = oc.get("remito_sin_link"), oc.get("remito_id", "")
                    hechas.append(it)
                    break
                except Exception as e:
                    ruta = erp._captura(f"error_recepcion_{it['numero']}")
                    self._log_archivo(traceback.format_exc())
                    self.log(f"  {texto}: intento {intento} falló ({e}). Captura: {ruta.name}")
                    it["error"] = str(e)
                    if demo or isinstance(e, ErrorCarga) and ("ya no" in str(e) or "cambió" in str(e)
                                                              or "No existe" in str(e)):
                        break  # no se arregla reintentando
                    erp.recargar()
            if it not in hechas:
                fallidas.append(it)
                self.app.eventos.put(("recepcion", (it["id"], f"❌ {it.get('error', 'error')}")))
            prog.completar(it["id"], f"{texto}: lista")
        # Control final: se recarga el ERP desde la base y se mira cada OC
        if hechas:
            prog.sumar(0, "Verificando en la base del ERP…")
            if not demo:
                time.sleep(2)
            erp.recargar()
        for it in hechas:
            oc = erp.leer_oc(it["oc_id"])
            ok = bool(oc) and all(l["recibida"] >= m - 0.001 for l, m in zip(oc["lineas"], it["objetivo"]))
            if ok and it.get("remito_sin_link"):
                texto = "⚠ Recepcionada, pero el remito no quedó guardado: elegila y apretá «Reenviar remito»"
            else:
                texto = f"✅ {it['numero']} recepcionada" if ok else "❌ no quedó en la base: volvé a recepcionarla"
            self.app.eventos.put(("recepcion", (it["id"], texto, it.get("remito_id", ""))))
            prog.avanzar(1, f"Verificado: {it['numero']}")
            if not ok:
                fallidas.append(it)
        prog.avanzar(len(fallidas) - sum(1 for it in fallidas if it in hechas))  # las que no se verificaron
        bien = len(hechas) - sum(1 for it in fallidas if it in hechas)
        resumen = f"✅ {bien} recepción(es) cargadas y verificadas en la base del ERP."
        if fallidas:
            resumen += f"\n\n❌ {len(fallidas)} NO quedaron:\n" + "\n".join(
                f"• {it['numero']} {it['proveedor']}: {it.get('error') or 'no quedó en la base'}" for it in fallidas)
            resumen += "\n\nQuedan en la lista: al volver a recepcionarlas se recibe solo lo que falte."
        self.app.eventos.put(("resumen", (resumen, bool(fallidas))))
        self.app.eventos.put(("recalcular", erp.leer_ocs()))

    def reenviar_remitos(self, lista: list[dict], demo: bool):
        """Vuelve a mandar el remito de recepciones que quedaron sin el archivo (no vuelve a recibir nada)."""
        erp = self._sesion(demo)
        bien, mal = [], []
        for it in lista:
            self.app.eventos.put(("recepcion", (it["id"], "⏳ reenviando el remito…", it.get("remito_id", ""))))
            try:
                ids = [it["remito_id"]] if it.get("remito_id") else erp.remitos_sin_link(it["oc_id"],
                                                                                       Path(it["archivo"]).name)
                if not ids:
                    ok = True  # ya tiene el link (o se arregló solo)
                else:
                    ok = all(erp.reenviar_archivo(it["oc_id"], rid, Path(it["archivo"])) for rid in ids)
            except Exception as e:
                self._log_archivo(traceback.format_exc())
                self.log(f"  {it['numero']}: no se pudo reenviar el remito ({e}).")
                ok = False
            (bien if ok else mal).append(it)
            self.app.eventos.put(("recepcion", (it["id"], f"✅ {it['numero']} recepcionada (remito guardado)" if ok
                                                else "⚠ El remito sigue sin guardarse: probá de nuevo más tarde", "")))
        resumen = f"✅ {len(bien)} remito(s) guardado(s)."
        if mal:
            resumen += "\n\n⚠ No se pudo guardar el remito de: " + ", ".join(it["numero"] for it in mal)
        self.app.eventos.put(("resumen", (resumen, bool(mal))))
