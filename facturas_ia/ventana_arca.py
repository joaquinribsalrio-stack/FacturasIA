"""Pestaña «Cruce con ARCA»: compara Mis Comprobantes (recibidos) con las OC del ERP. Solo lee.

ARCA tiene todas las facturas que le emitieron a cada CUIT (AJO, NYMA, TUYA, CDC): comparándolas con el ERP se ve
qué falta cargar, qué se cargó con otro importe y qué quedó cargado dos veces. Las que faltan pasan a la pestaña
Facturas: con su PDF (lo lee la IA) o, si no lo tenés, con los datos de ARCA y una hoja que los resume.
"""
import queue
import threading
import tkinter as tk
from datetime import date, timedelta
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import arca, estilo, facturas
from .util import parse_fecha, pesos
from .ventana import TIPOS_ARCHIVO, tabla_flexible

COLORES = {arca.FALTA: estilo.FILA_FALTA, arca.IMPORTE: estilo.FILA_DUDOSO, arca.DUPLICADA: estilo.FILA_INCOMPLETO,
           arca.CARGADA: estilo.FILA_OK, arca.CERO: estilo.FILA_GRIS}
ORDEN = (arca.FALTA, arca.IMPORTE, arca.DUPLICADA, arca.CARGADA, arca.CERO)


class PanelArca(ttk.Frame):
    def __init__(self, padre, app):
        super().__init__(padre)
        self.app = app
        self.comps: list[arca.Comprobante] = []
        self.filas: list[dict] = []
        self.orden: list[dict] = []
        self.filtro = None
        self.v_desde, self.v_hasta = tk.StringVar(), tk.StringVar()
        self.periodo = None  # (desde, hasta) que se muestra y se baja; None = todas las fechas
        self.bajando = None  # la descarga de ARCA en curso
        self.cola = queue.Queue()
        self._armar_acciones()  # abajo primero: así nunca queda cortado
        self._armar_barra()
        self._armar_tabla()
        self.pintar()

    # ---------- armado ----------
    def _armar_barra(self):
        per = ttk.Frame(self, padding=(16, 10, 16, 2))
        per.pack(fill="x")
        ttk.Label(per, text="Período:", style="Negrita.TLabel").pack(side="left", padx=(0, 8))
        for dias in (7, 15, 30):
            ttk.Button(per, text=f"Últimos {dias} días", command=lambda d=dias: self._ultimos(d)).pack(
                side="left", padx=(0, 6))
        ttk.Label(per, text="   Desde").pack(side="left")
        e1 = ttk.Entry(per, textvariable=self.v_desde, width=11)
        e1.pack(side="left", padx=4)
        ttk.Label(per, text="Hasta").pack(side="left")
        e2 = ttk.Entry(per, textvariable=self.v_hasta, width=11)
        e2.pack(side="left", padx=4)
        for e in (e1, e2):
            e.bind("<Return>", lambda ev: self._aplicar_fechas())
        ttk.Button(per, text="Aplicar", command=self._aplicar_fechas).pack(side="left", padx=(4, 6))
        ttk.Button(per, text="Todas las fechas", style="Enlace.TButton", command=self._todas_fechas).pack(side="left")

        arriba = ttk.Frame(self, padding=(16, 6, 16, 4))
        arriba.pack(fill="x")
        self.b_bajar = estilo.ayuda(
            ttk.Button(arriba, text="⬇  Bajar de ARCA", style="Principal.TButton", command=self._bajar),
            "Se abre ARCA en una ventana de Edge: vos ponés tu CUIT y clave fiscal, y el programa baja solo los "
            "Recibidos del período elegido de todas las empresas que representás, y los cruza con el ERP.")
        self.b_bajar.pack(side="left")
        self.b_cancelar = ttk.Button(arriba, text="Cancelar", command=self._cancelar_bajada)
        estilo.ayuda(ttk.Button(arriba, text="📂  Abrir archivo…", command=self._abrir),
                     "Si ya bajaste el Excel de Mis Comprobantes › Recibidos (podés elegir varios).").pack(
            side="left", padx=8)
        ttk.Button(arriba, text="Limpiar", style="Enlace.TButton", command=self._limpiar).pack(side="left")
        ttk.Label(arriba, text="   CUIT para ingresar:").pack(side="left")
        self.v_cuit = tk.StringVar(value=self.app.cfg.get("cuit_arca", ""))
        estilo.ayuda(ttk.Entry(arriba, textvariable=self.v_cuit, width=13),
                     "Queda guardado en esta PC: en ARCA solo tenés que poner la clave fiscal.").pack(
            side="left", padx=4)
        self.lbl_bajada = ttk.Label(arriba, style="Suave.TLabel")
        self.lbl_bajada.pack(side="left", padx=12, fill="x", expand=True)
        self._ultimos(30, pintar=False)

        self.fr_contadores = ttk.Frame(self, padding=(16, 6))
        self.fr_contadores.pack(fill="x")
        self.contadores = {}
        for est, color in ((None, estilo.MARCA_CLARA),) + tuple((e, COLORES[e]) for e in ORDEN):
            lbl = tk.Label(self.fr_contadores, bg=color, fg=estilo.TEXTO, padx=10, pady=4, cursor="hand2",
                           font=estilo.LETRA, highlightthickness=2, highlightbackground=estilo.FONDO)
            lbl.pack(side="left", padx=(0, 6))
            lbl.bind("<Button-1>", lambda e, est=est: self._filtrar(est))
            self.contadores[est] = lbl
        self.lbl_falta = ttk.Label(self.fr_contadores, style="Negrita.TLabel")
        self.lbl_falta.pack(side="right")

    def _armar_tabla(self):
        marco = ttk.Frame(self, padding=(16, 0))
        marco.pack(fill="both", expand=True)
        self.tabla = tabla_flexible(marco, [
            ("estado", "Estado", 14, 130, "w"), ("fecha", "Fecha", 8, 80, "w"),
            ("comp", "Comprobante", 15, 150, "w"), ("cuit", "CUIT", 10, 100, "w"),
            ("emisor", "Emisor (ARCA)", 20, 150, "w"), ("total", "Total ARCA", 10, 100, "e"),
            ("prov", "Proveedor ERP", 14, 110, "w"), ("oc", "OC", 8, 80, "w"),
            ("erp", "Total ERP", 10, 100, "e"), ("detalle", "Detalle", 28, 200, "w")], alto=18)
        self.tabla.configure(selectmode="extended")
        self.tabla.marco.pack(fill="both", expand=True)
        for e, color in COLORES.items():
            self.tabla.tag_configure(e, background=color)
        self.tabla.bind("<Double-1>", lambda e: self._cargar_faltantes())
        self.tabla.bind("<<TreeviewSelect>>", lambda e: self._habilitar())
        self.lbl_vacia = tk.Label(
            marco, bg=estilo.SUPERFICIE, fg=estilo.TEXTO_SUAVE, font=("Segoe UI", 11), justify="left",
            text="1.  Elegí el período (7, 15, 30 días o las fechas que quieras).\n"
                 "2.  Apretá  ⬇ Bajar de ARCA,  ingresá con tu CUIT y clave fiscal en la ventana que se abre,\n"
                 "     y el programa baja solo los Recibidos de cada empresa (AJO, NYMA, TUYA, CDC).\n"
                 "3.  Vas a ver qué facturas te emitieron y NO están en el ERP, cuáles tienen otro importe\n"
                 "     y cuáles se cargaron dos veces. Solo se lee el ERP: no se cambia nada.\n\n"
                 "Las que faltan las podés pasar a la pestaña Facturas para cargarlas (con su PDF o con los datos "
                 "de ARCA).")

    def _armar_acciones(self):
        abajo = ttk.Frame(self, padding=(16, 8, 16, 12))
        abajo.pack(fill="x", side="bottom")
        self.lbl_resumen = ttk.Label(abajo, style="Suave.TLabel")
        self.lbl_resumen.pack(side="left")
        self.b_exportar = estilo.ayuda(ttk.Button(abajo, text="📊  Exportar a Excel…", command=self._exportar),
                                       "Guarda el resultado en una planilla (con colores y filtros) para revisarla "
                                       "o pasársela a alguien.")
        self.b_exportar.pack(side="right", padx=(8, 0))
        self.b_cargar = estilo.ayuda(
            ttk.Button(abajo, text="➕  Pasar faltantes a Facturas…", style="Principal.TButton",
                       command=self._cargar_faltantes),
            "Seleccioná una o varias «No está en el ERP» (o doble clic en una) y pasan a la pestaña Facturas para "
            "cargarlas. Por cada una podés elegir el PDF (lo lee la IA); si no lo tenés, se arma con los datos de "
            "ARCA y se adjunta una hoja que los resume.")
        self.b_cargar.pack(side="right")

    # ---------- datos ----------
    def _abrir(self):
        rutas = filedialog.askopenfilenames(parent=self, title="Archivos de Mis Comprobantes (ARCA)",
                                            filetypes=[("Excel, CSV o ZIP de ARCA", "*.xlsx *.csv *.zip *.txt"),
                                                       ("Todos", "*.*")])
        if not rutas:
            return
        self._sumar_archivos(rutas)
        fechas = [c.fecha for c in self.comps if c.fecha]
        if fechas:  # archivo bajado a mano: el período pasa a ser el del archivo
            self.v_desde.set(f"{min(fechas):%d/%m/%Y}")
            self.v_hasta.set(f"{max(fechas):%d/%m/%Y}")
            self.periodo = (min(fechas), max(fechas))
            self.pintar()

    def _sumar_archivos(self, rutas):
        self.winfo_toplevel().config(cursor="watch")
        self.update()
        errores, nuevos = [], 0
        ya = {(c.cuit, c.letra, c.es_nc, c.pto, c.nro) for c in self.comps}
        for r in rutas:
            try:
                for c in arca.leer(Path(r)):
                    clave = (c.cuit, c.letra, c.es_nc, c.pto, c.nro)
                    if clave not in ya:  # el mismo comprobante en dos archivos cuenta una vez
                        ya.add(clave)
                        self.comps.append(c)
                        nuevos += 1
            except Exception as e:
                errores.append(f"{Path(r).name}: {e}")
        self.comps.sort(key=lambda c: (c.fecha or date.min, c.emisor))
        self.cruzar()
        self.winfo_toplevel().config(cursor="")
        self.app.log(f"Cruce con ARCA: {nuevos} comprobantes leídos de {len(rutas)} archivo(s).")
        if errores:
            messagebox.showwarning("Cruce con ARCA", "No se pudieron leer:\n\n" + "\n".join(errores), parent=self)

    def cruzar(self):
        """Vuelve a comparar con las OC que tiene el programa (también después de Actualizar datos del ERP)."""
        self.filas = arca.cruzar(self.comps, self.app.ocs, self.app.maestros or {}) if self.comps else []
        self.pintar()

    def _limpiar(self):
        self.comps, self.filas, self.filtro = [], [], None
        self.pintar()

    def _filtrar(self, est):
        self.filtro = est
        self.pintar()

    def pintar(self):
        self.tabla.delete(*self.tabla.get_children())
        cont = {e: 0 for e in ORDEN}
        falta = 0.0
        filas = [f for f in self.filas if self._en_periodo(f["comp"])]
        for f in filas:
            cont[f["estado"]] += 1
            if f["estado"] == arca.FALTA:
                falta += -f["comp"].total if f["comp"].es_nc else f["comp"].total
        self.orden = sorted(filas, key=lambda f: ORDEN.index(f["estado"]))
        for i, f in enumerate(self.orden):
            if self.filtro and f["estado"] != self.filtro:
                continue
            c = f["comp"]
            signo = "−" if c.es_nc else ""
            self.tabla.insert("", "end", iid=str(i), tags=(f["estado"],), values=(
                arca.ESTADOS[f["estado"]], c.fecha.strftime("%d/%m/%Y") if c.fecha else "", c.numero, c.cuit,
                c.emisor, signo + pesos(c.total), f["proveedor"] or "—", ", ".join(f["ocs"]) or "—",
                "" if f["total_erp"] is None else signo + pesos(f["total_erp"]), f["detalle"]))
        textos = {None: f"Todos  {len(filas)}", arca.FALTA: f"❌ No están en el ERP  {cont[arca.FALTA]}",
                  arca.IMPORTE: f"⚠ Importe distinto  {cont[arca.IMPORTE]}",
                  arca.DUPLICADA: f"⚠ Cargadas dos veces  {cont[arca.DUPLICADA]}",
                  arca.CARGADA: f"✅ Cargadas  {cont[arca.CARGADA]}",
                  arca.CERO: f"➖ En $0  {cont[arca.CERO]}"}
        for est, lbl in self.contadores.items():
            lbl.config(text=textos[est], highlightbackground=estilo.MARCA if est == self.filtro else estilo.FONDO)
        self.lbl_falta.config(text=f"Sin cargar en el ERP: {pesos(falta)}" if cont[arca.FALTA] else "")
        if self.comps:
            fechas = [f["comp"].fecha for f in filas if f["comp"].fecha]
            self.lbl_resumen.config(text=f"{len(filas)} comprobantes de ARCA"
                                         + (f" del {min(fechas):%d/%m/%Y} al {max(fechas):%d/%m/%Y}" if fechas else "")
                                         + f" · comparados con {len(self.app.ocs)} OC del ERP")
            self.lbl_vacia.place_forget()
        else:
            self.lbl_resumen.config(text="")
            self.lbl_vacia.place(relx=0.5, rely=0.42, anchor="center")
        self.b_exportar.state(["!disabled"] if filas else ["disabled"])
        self._habilitar()

    # ---------- período ----------
    def _ultimos(self, dias: int, pintar=True):
        hoy = date.today()
        self.v_desde.set(f"{hoy - timedelta(days=dias - 1):%d/%m/%Y}")
        self.v_hasta.set(f"{hoy:%d/%m/%Y}")
        self.periodo = (hoy - timedelta(days=dias - 1), hoy)
        if pintar:
            self.pintar()

    def _leer_fechas(self):
        try:
            desde, hasta = parse_fecha(self.v_desde.get()), parse_fecha(self.v_hasta.get())
        except ValueError:
            messagebox.showwarning("Período", "Escribí las fechas así: 01/12/2026", parent=self)
            return None
        if desde > hasta:
            desde, hasta = hasta, desde
        if (hasta - desde).days > 365:
            messagebox.showwarning("Período", "ARCA deja consultar hasta un año por vez.", parent=self)
            return None
        return desde, hasta

    def _aplicar_fechas(self):
        p = self._leer_fechas()
        if p:
            self.periodo = p
            self.pintar()

    def _todas_fechas(self):
        self.periodo = None
        self.pintar()

    def _en_periodo(self, c) -> bool:
        return not self.periodo or not c.fecha or self.periodo[0] <= c.fecha <= self.periodo[1]

    # ---------- descarga de ARCA ----------
    def _bajar(self):
        if self.bajando:
            return
        p = self._leer_fechas()
        if not p:
            return
        self.periodo = p
        desde, hasta = p
        from . import arca_descarga, config
        cuit = "".join(ch for ch in self.v_cuit.get() if ch.isdigit())
        if cuit != self.app.cfg.get("cuit_arca", ""):
            self.app.cfg["cuit_arca"] = cuit
            try:
                config.guardar_config(self.app.cfg)
            except OSError:
                pass
        self._cancelar = threading.Event()
        self.bajando = arca_descarga.DescargaArca(lambda t: self.cola.put(("aviso", t)), self._cancelar.is_set,
                                                  cuit)

        def correr():
            try:
                self.cola.put(("fin", self.bajando.bajar(desde, hasta)))
            except arca_descarga.Cancelado:
                self.cola.put(("fin", None))
            except Exception as e:
                self.cola.put(("error", str(e)))
        threading.Thread(target=correr, daemon=True).start()
        self.b_bajar.state(["disabled"])
        self.b_cancelar.pack(side="left", padx=(8, 0), after=self.b_bajar)
        self.lbl_bajada.config(text=f"Abriendo ARCA para bajar del {desde:%d/%m/%Y} al {hasta:%d/%m/%Y}…",
                               foreground=estilo.MARCA)
        self.app.log("ARCA: se abrió la ventana para ingresar con clave fiscal.")
        self.after(300, self._mirar_bajada)

    def _cancelar_bajada(self):
        if self.bajando:
            self._cancelar.set()
            self.lbl_bajada.config(text="Cancelando…")

    def _mirar_bajada(self):
        fin = None
        try:
            while True:
                tipo, dato = self.cola.get_nowait()
                if tipo == "aviso":
                    self.lbl_bajada.config(text=dato)
                    self.app.log(f"ARCA: {dato}")
                else:
                    fin = (tipo, dato)
        except queue.Empty:
            pass
        if not fin:
            self.after(300, self._mirar_bajada)
            return
        self.bajando = None
        self.b_bajar.state(["!disabled"])
        self.b_cancelar.pack_forget()
        tipo, dato = fin
        if tipo == "error":
            self.lbl_bajada.config(text=f"No se pudo bajar: {dato}", foreground=estilo.ROJO)
            messagebox.showerror("ARCA", f"No se pudo bajar de ARCA:\n\n{dato}", parent=self)
            return
        if dato is None:
            self.lbl_bajada.config(text="Cancelado.", foreground=estilo.TEXTO_SUAVE)
            return
        self.lbl_bajada.config(text=f"Listo: {len(dato)} archivo(s) bajados de ARCA y cruzados con el ERP.",
                               foreground=estilo.VERDE)
        if dato:
            self._sumar_archivos(dato)

    # ---------- acciones ----------
    def _faltantes_elegidas(self) -> list:
        return [self.orden[int(i)]["comp"] for i in self.tabla.selection()
                if self.orden[int(i)]["estado"] == arca.FALTA]

    def _habilitar(self):
        self.b_cargar.state(["!disabled"] if self._faltantes_elegidas() else ["disabled"])

    def _cargar_faltantes(self):
        """Las faltantes elegidas pasan a la pestaña Facturas: con su PDF o con los datos de ARCA."""
        comps = self._faltantes_elegidas()
        if not comps:
            if self.tabla.selection():
                messagebox.showinfo("Cruce con ARCA", "Solo se pueden pasar las que dicen «No está en el ERP».",
                                    parent=self)
            return
        panel = self.app.panel
        if panel is None:
            return
        con_pdf, sin_pdf = [], []
        for c in comps:
            ruta = filedialog.askopenfilename(
                parent=self, title=f"PDF o foto de {c.numero} · {c.emisor} · {pesos(c.total)}  "
                                   "(Cancelar = usar los datos de ARCA)", filetypes=TIPOS_ARCHIVO)
            if ruta:
                con_pdf.append((Path(ruta), c))
                continue
            f = facturas.desde_arca(c)
            f.archivo = str(arca.hoja_comprobante(c))
            sin_pdf.append(f)
        panel.agregar_desde_arca(con_pdf, sin_pdf)
        self.app.mostrar_pestana(panel)
        if con_pdf:
            self.app.log(f"Cruce con ARCA: {len(con_pdf)} factura(s) pasan a Facturas para leerlas con IA.")
        if sin_pdf:
            self.app.log(f"Cruce con ARCA: {len(sin_pdf)} factura(s) pasan a Facturas con los datos de ARCA.")

    def _exportar(self):
        destino = filedialog.asksaveasfilename(parent=self, title="Guardar el cruce", defaultextension=".xlsx",
                                               initialfile=f"Cruce ARCA {date.today():%Y-%m-%d}.xlsx",
                                               filetypes=[("Excel", "*.xlsx")])
        if not destino:
            return
        try:
            arca.exportar(self.orden, Path(destino))
        except PermissionError:
            messagebox.showerror("Exportar", "No se pudo guardar: ¿está abierto en Excel? Cerralo y probá de nuevo.",
                                 parent=self)
            return
        messagebox.showinfo("Exportar", f"Guardado en:\n{destino}", parent=self)
