"""Pantalla de facturas: se leen con IA, se revisan (proveedor, centro y producto de cada ítem) y se cargan en lote.

Nada se da de alta en el maestro ni se carga sin que el usuario lo vea acá y lo confirme.
Se acomoda al tamaño de la ventana: columnas proporcionales, textos que se cortan en renglones
y un divisor entre la lista y el detalle que se puede arrastrar.
"""
import queue
import threading
import tkinter as tk
from datetime import date, timedelta
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import contador, estilo, facturas, ia, reglas
from .movimiento import Movimiento
from .util import CENTROS, MEDIOS, parse_fecha, pesos

BLOQUEAN = ("No se encontraron ítems", "no da el total", "Los ítems suman",
            "No se pudieron leer todos los datos", "cuentas NO cierran", "Revisá el ítem", "muy chica")
# En una nota de crédito los ítems no se cargan (el ERP solo pide importes): bloquean solo los totales
BLOQUEAN_NC = ("no da el total", "No se pudieron leer todos los datos", "muy chica")
# Hasta dónde se carga: (texto, valor). Por defecto solo la orden.
PASOS = (("Solo la orden", "orden"), ("Orden y recepción", "recepcion"),
         ("Hasta la factura", "factura"), ("Factura y pago", "pago"))
ESTADOS_CON_NC = ("Recibida", "Facturada")  # el ERP solo acepta comprobantes nuevos hasta que hay pago
UNIDADES_BASE = ["UNIDAD", "KILO", "LITRO", "CAJA", "PACK", "PAQUETE", "BOTELLA", "DOCENA", "BARRAS"]
TIPOS_ARCHIVO = [("Facturas (PDF o foto)", "*.pdf *.jpg *.jpeg *.png *.webp"), ("PDF", "*.pdf"),
                 ("Fotos", "*.jpg *.jpeg *.png *.webp")]


def _tiempo_restante(seg: float) -> str:
    seg = max(0, int(seg))
    if seg < 20:
        return "falta poco"
    if seg < 60:
        return f"faltan ≈ {seg} s"
    m, s_ = divmod(seg, 60)
    if m < 10:
        return f"faltan ≈ {m} min {s_ // 10 * 10:02d} s" if s_ >= 10 else f"faltan ≈ {m} min"
    return f"faltan ≈ {m} min"


def tabla_flexible(padre, columnas: list[tuple], alto: int) -> ttk.Treeview:
    """Treeview con barra de desplazamiento cuyas columnas se reparten el ancho según su peso.

    columnas: (clave, título, peso, mínimo en px, alineación)."""
    marco = ttk.Frame(padre)
    t = ttk.Treeview(marco, columns=[c[0] for c in columnas], show="headings", height=alto)
    for clave, titulo, _peso, minimo, alinea in columnas:
        t.heading(clave, text=titulo, anchor=alinea)
        t.column(clave, minwidth=minimo, width=minimo, anchor=alinea, stretch=True)
    sb = ttk.Scrollbar(marco, orient="vertical", command=t.yview)
    t.configure(yscrollcommand=sb.set)
    sb.pack(side="right", fill="y")
    t.pack(side="left", fill="both", expand=True)
    total = sum(c[2] for c in columnas)

    def repartir(e):
        libre = max(e.width - 4, sum(c[3] for c in columnas))
        for clave, _t, peso, minimo, _a in columnas:
            t.column(clave, width=max(minimo, int(libre * peso / total)))

    t.bind("<Configure>", repartir)
    t.marco = marco
    return t


def texto_que_se_acomoda(label: ttk.Label, contenedor, margen=24):
    """El texto se corta en renglones según el ancho del contenedor (nunca queda cortado a la derecha)."""
    contenedor.bind("<Configure>", lambda e: label.config(wraplength=max(200, e.width - margen)), add="+")


class PanelFacturas(ttk.Frame):
    def __init__(self, padre, app):
        super().__init__(padre)
        self.app = app
        self.demo = app.demo
        self.facts: list[dict] = []
        self.leyendo = False
        self.cola_lectura = queue.Queue()
        self._prog = None  # (inicio, hechos, total, texto, cuándo llegó) de la carga en curso
        self.origen_drive = {}  # archivo bajado de Drive -> (id en Drive, carpeta de origen, nombre)
        self._drive = None
        self.recargar_maestros()

        self.v_paso = tk.StringVar(value="orden")
        self.v_medio = tk.StringVar(value="Transferencia")
        self.v_fpago = tk.StringVar(value=date.today().strftime("%d/%m/%Y"))
        self.v_nro = tk.StringVar()

        self._armar_acciones()   # abajo primero: así nunca queda cortado
        self._armar_barra()
        # Lista arriba y detalle abajo, con un divisor que se arrastra (cada parte tiene un alto mínimo)
        self.divisor = tk.PanedWindow(self, orient="vertical", bg=estilo.FONDO, bd=0, sashwidth=10,
                                      sashrelief="flat", opaqueresize=True, sashcursor="sb_v_double_arrow")
        self.divisor.pack(fill="both", expand=True, padx=16, pady=(4, 0))
        self.divisor.add(self._armar_lista(self.divisor), minsize=110, stretch="always")
        self.divisor.add(self._armar_detalle(self.divisor), minsize=250, stretch="always")
        self.after(200, self._ubicar_divisor)
        self._paso_elegido()
        self._pintar()

    # ---------- armado ----------
    def _ubicar_divisor(self):
        """Al abrir: la lista ocupa un tercio y el detalle (con los ítems) el resto."""
        alto = self.divisor.winfo_height()
        if alto > 1:
            self.divisor.sash_place(0, 0, max(110, int(alto * 0.28)))

    def _armar_barra(self):
        barra = ttk.Frame(self, padding=(16, 12, 16, 4))
        barra.pack(fill="x")
        self.botones_leer = [
            estilo.ayuda(ttk.Button(barra, text="📂  Agregar facturas", style="Principal.TButton",
                                    command=self._agregar),
                         "Elegí uno o varios archivos (PDF o fotos). Cada archivo es una factura o nota de crédito."),
            estilo.ayuda(ttk.Button(barra, text="☁  Desde Drive", command=self._desde_drive),
                         "Facturas escaneadas en tu carpeta de Google Drive («Por cargar» y «Cargadas»). "
                         "Se conecta en ⚙ Configuración › Google Drive."),
            estilo.ayuda(ttk.Button(barra, text="📑  Varias hojas", command=self._agregar_hojas),
                         "Para una factura que vino en 2 o más hojas: elegí TODAS sus hojas juntas."),
            estilo.ayuda(ttk.Button(barra, text="🤖  Volver a leer", command=self._releer),
                         "Vuelve a leer con IA la factura seleccionada (por ejemplo, si leyó algo mal)."),
        ]
        for i, b in enumerate(self.botones_leer):
            b.pack(side="left", padx=(0 if i == 0 else 8, 0))
        ttk.Button(barra, text="Quitar", command=self._quitar).pack(side="left", padx=8)
        self.lbl_resumen = ttk.Label(barra, style="Negrita.TLabel")
        self.lbl_resumen.pack(side="right")
        self.lbl_leyendo = ttk.Label(barra, style="Suave.TLabel")
        self.lbl_leyendo.pack(side="left", padx=8, fill="x", expand=True)
        # Barra de lectura: una franja debajo de los botones, solo mientras se leen facturas
        self.barra_botones = barra
        self.fr_lectura = ttk.Frame(self, padding=(16, 0, 16, 4))
        self.fr_lectura.columnconfigure(0, weight=1)
        self.barra_lectura = ttk.Progressbar(self.fr_lectura, mode="determinate", maximum=1000)
        self.barra_lectura.grid(row=0, column=0, sticky="we")
        self.lbl_lectura_falta = ttk.Label(self.fr_lectura, style="Negrita.TLabel")
        self.lbl_lectura_falta.grid(row=0, column=1, sticky="e", padx=(12, 0))
        self.lbl_lectura = ttk.Label(self.fr_lectura, style="Suave.TLabel")
        self.lbl_lectura.grid(row=1, column=0, columnspan=2, sticky="w", pady=(2, 0))
        self._lect = None  # estado de la lectura en curso

    def _armar_lista(self, padre):
        marco = ttk.Frame(padre)
        self.tabla = tabla_flexible(marco, [
            ("archivo", "Archivo", 2, 120, "w"), ("proveedor", "Proveedor ERP", 2, 120, "w"),
            ("numero", "Comprobante", 1.6, 130, "w"), ("fecha", "Fecha", 0.9, 82, "w"),
            ("total", "Total", 1.1, 100, "e"), ("centro", "Centro", 0.7, 60, "w"),
            ("estado", "Estado", 3.5, 180, "w")], 4)
        self.tabla.marco.pack(fill="both", expand=True)
        self.tabla.bind("<<TreeviewSelect>>", lambda e: self._mostrar())
        for tag, color in (("ok", estilo.FILA_OK), ("lista", estilo.FILA_LISTA), ("revisar", estilo.FILA_DUDOSO),
                           ("no", estilo.FILA_FALTA)):
            self.tabla.tag_configure(tag, background=color)
        self.lbl_vacia = tk.Label(
            self.tabla.marco, bg=estilo.SUPERFICIE, fg=estilo.TEXTO_SUAVE, font=("Segoe UI", 11), justify="left",
            text="1.  Agregá facturas (PDF o fotos): la IA las lee.\n"
                 "2.  Revisá cada una abajo: proveedor, centro y producto de cada ítem.\n"
                 "3.  Elegí hasta dónde cargar y apretá  ▶ Cargar facturas listas.")
        return marco

    def _armar_detalle(self, padre):
        det = ttk.LabelFrame(padre, text="Factura seleccionada", padding=(12, 8))
        det.columnconfigure(0, weight=1)
        self.lbl_emisor = ttk.Label(det, font=estilo.LETRA_TITULO, foreground=estilo.MARCA_OSCURA)
        self.lbl_emisor.grid(row=0, column=0, sticky="we")
        self.lbl_importes = ttk.Label(det, style="Suave.TLabel")
        self.lbl_importes.grid(row=1, column=0, sticky="we", pady=(2, 6))
        for lbl in (self.lbl_emisor, self.lbl_importes):
            texto_que_se_acomoda(lbl, det)

        # Centro y proveedor: en una grilla que se reparte el ancho
        fila = ttk.Frame(det)
        fila.grid(row=2, column=0, sticky="we")
        fila.columnconfigure(3, weight=1)
        self.v_prov, self.v_centro = tk.StringVar(), tk.StringVar()
        ttk.Label(fila, text="Centro", style="Negrita.TLabel").grid(row=0, column=0, sticky="w", padx=(0, 6))
        self.cb_centro = ttk.Combobox(fila, textvariable=self.v_centro, values=CENTROS, width=8, state="readonly")
        self.cb_centro.grid(row=0, column=1, sticky="w", padx=(0, 18))
        self.cb_centro.bind("<<ComboboxSelected>>", lambda e: self._centro_elegido())
        ttk.Label(fila, text="Proveedor ERP", style="Negrita.TLabel").grid(row=0, column=2, sticky="w", padx=(0, 6))
        # No estricto: "Nuevo proveedor…" pone un nombre que todavía no está en el maestro
        self.cb_prov = estilo.sugerencias(ttk.Combobox(fila, textvariable=self.v_prov, values=self.provs))
        self.cb_prov.grid(row=0, column=3, sticky="we")
        self.cb_prov.bind("<<ComboboxSelected>>", lambda e: self._prov_elegido())
        ttk.Button(fila, text="Nuevo proveedor…", command=self._nuevo_prov).grid(row=0, column=4, padx=(8, 0))
        b_desc = ttk.Button(fila, text="Descuento general…", command=self._descuento_general)
        b_desc.grid(row=0, column=5, padx=(8, 0))
        estilo.ayuda(b_desc, "Corregir el descuento sobre el total de la factura (en % o en pesos). "
                             "El descuento de cada renglón se corrige con doble clic en el ítem.")
        # Solo aparece si falta el centro (si no, el receptor va en el renglón de importes)
        self.lbl_receptor = ttk.Label(det, foreground=estilo.ROJO)
        texto_que_se_acomoda(self.lbl_receptor, det)

        # Solo para notas de crédito: con qué factura de la lista o con qué OC del ERP va
        self.fr_nc = ttk.Frame(det)
        self.fr_nc.columnconfigure(1, weight=1)
        ttk.Label(self.fr_nc, text="Nota de crédito para", style="Negrita.TLabel").grid(row=0, column=0, padx=(0, 6))
        self.v_destino = tk.StringVar()
        self.cb_destino = ttk.Combobox(self.fr_nc, textvariable=self.v_destino, state="readonly")
        self.cb_destino.grid(row=0, column=1, sticky="we")
        self.cb_destino.bind("<<ComboboxSelected>>", lambda e: self._destino_elegido())

        # Solo para facturas: si el proveedor tiene OC sin factura, se puede completar una en vez de crear otra
        self.fr_oc = ttk.Frame(det)
        self.fr_oc.columnconfigure(1, weight=1)
        ttk.Label(self.fr_oc, text="Orden de compra", style="Negrita.TLabel").grid(row=0, column=0, padx=(0, 6))
        self.v_oc = tk.StringVar()
        self.cb_oc = ttk.Combobox(self.fr_oc, textvariable=self.v_oc, state="readonly")
        self.cb_oc.grid(row=0, column=1, sticky="we")
        self.cb_oc.bind("<<ComboboxSelected>>", lambda e: self._oc_elegida())
        estilo.ayuda(self.cb_oc, "Si la orden ya se cargó en el ERP (sin la factura), elegila: se le agrega la "
                                 "recepción, la factura y el pago a esa OC en vez de crear otra.")

        self.lbl_avisos = ttk.Label(det, foreground=estilo.ROJO)
        self.lbl_avisos.grid(row=5, column=0, sticky="we", pady=(6, 2))
        texto_que_se_acomoda(self.lbl_avisos, det)
        self.items = tabla_flexible(det, [
            ("item", "Ítem de la factura", 3, 160, "w"), ("cant", "Cant.", 0.7, 55, "e"),
            ("precio", "Precio", 1, 85, "e"), ("desc", "Desc.", 0.8, 70, "e"), ("subtotal", "Subtotal", 1.1, 95, "e"),
            ("producto", "Producto ERP", 2.6, 150, "w"), ("categoria", "Categoría", 1.3, 95, "w"),
            ("unidad", "Unidad", 0.8, 65, "w"), ("conf", "Coincidencia", 1.3, 95, "w")], 6)
        self.items.marco.grid(row=6, column=0, sticky="nsew")
        det.rowconfigure(6, weight=1)
        self.items.bind("<Double-1>", lambda e: self._elegir_producto())
        self.items.tag_configure("falta", background=estilo.FILA_FALTA)
        self.items.tag_configure("nuevo", background=estilo.FILA_LISTA)
        self.items.heading("producto", text="Producto ERP  (doble clic)")
        estilo.ayuda(self.items, "Doble clic en un ítem para elegir el producto (existente o nuevo) "
                                 "o corregir cantidad y precio.")
        return det

    def _armar_acciones(self):
        """Abajo: hasta dónde cargar (y el pago, si se eligió) y el botón de carga."""
        abajo = tk.Frame(self, bg=estilo.SUPERFICIE, highlightthickness=1, highlightbackground=estilo.BORDE,
                         padx=16, pady=10)
        abajo.pack(fill="x", side="bottom", padx=16, pady=(8, 12))
        abajo.columnconfigure(1, weight=1)
        tk.Label(abajo, text="Cargar hasta", bg=estilo.SUPERFICIE, fg=estilo.MARCA_OSCURA,
                 font=estilo.LETRA_NEGRITA).grid(row=0, column=0, sticky="w", padx=(0, 10))
        pasos = tk.Frame(abajo, bg=estilo.SUPERFICIE)
        pasos.grid(row=0, column=1, sticky="w")
        self.botones_paso = {}
        for texto, valor in PASOS:
            b = tk.Radiobutton(pasos, text=texto, value=valor, variable=self.v_paso, indicatoron=False,
                               command=self._paso_elegido, font=estilo.LETRA, bd=0, padx=12, pady=5,
                               cursor="hand2", relief="flat", highlightthickness=1, highlightbackground=estilo.BORDE,
                               bg=estilo.SUPERFICIE, fg=estilo.TEXTO, activebackground=estilo.MARCA_CLARA,
                               selectcolor=estilo.MARCA)
            b.pack(side="left", padx=(0, 4))
            self.botones_paso[valor] = b
        estilo.ayuda(pasos, "Solo la orden: se emite la OC y nada más (lo habitual).\n"
                            "Orden y recepción / Hasta la factura: avanza más etapas.\n"
                            "Factura y pago: también registra la orden de pago.\n"
                            "Más adelante, al cargar la misma factura hasta otra etapa, se completa esa misma OC.")
        # Datos del pago: solo con «Factura y pago»
        self.fr_pago = tk.Frame(abajo, bg=estilo.SUPERFICIE)
        for i, (t, w) in enumerate((
                ("Medio", ttk.Combobox(self.fr_pago, textvariable=self.v_medio, values=MEDIOS, width=17,
                                       state="readonly")),
                ("Fecha de pago", estilo.campo_fecha(self.fr_pago, self.v_fpago)),
                ("Nº de operación", ttk.Entry(self.fr_pago, textvariable=self.v_nro, width=16)))):
            tk.Label(self.fr_pago, text=t, bg=estilo.SUPERFICIE, fg=estilo.TEXTO_SUAVE).grid(
                row=0, column=2 * i, sticky="w", padx=(0 if i == 0 else 14, 6))
            w.grid(row=0, column=2 * i + 1, sticky="w")
        self.b_cargar = estilo.ayuda(
            ttk.Button(abajo, text="▶  Cargar facturas listas", style="Cargar.TButton", command=self._cargar),
            "Carga en el ERP las que dicen «Lista para cargar» (antes te muestra un resumen para confirmar).")
        self.b_cargar.grid(row=0, column=2, sticky="e", padx=(12, 0))
        # Barra de progreso: aparece mientras se carga (con lo que está haciendo y el tiempo que falta)
        self.fr_progreso = tk.Frame(abajo, bg=estilo.SUPERFICIE)
        self.fr_progreso.columnconfigure(0, weight=1)
        self.barra = ttk.Progressbar(self.fr_progreso, mode="determinate", maximum=1)
        self.barra.grid(row=0, column=0, sticky="we")
        self.lbl_falta = tk.Label(self.fr_progreso, bg=estilo.SUPERFICIE, fg=estilo.MARCA_OSCURA,
                                  font=estilo.LETRA_NEGRITA)
        self.lbl_falta.grid(row=0, column=1, sticky="e", padx=(12, 0))
        self.lbl_progreso = tk.Label(self.fr_progreso, bg=estilo.SUPERFICIE, fg=estilo.TEXTO_SUAVE, anchor="w",
                                     justify="left")
        self.lbl_progreso.grid(row=1, column=0, columnspan=2, sticky="we", pady=(4, 0))
        abajo.bind("<Configure>", lambda e: self.lbl_progreso.config(wraplength=max(200, e.width - 60)), add="+")

    # ---------- barra de progreso ----------
    def progreso(self, hechos: int, total: int, texto: str):
        """Llega del hilo de carga: avanza la barra y recalcula el tiempo que falta."""
        import time
        ahora = time.time()
        if self._prog is None:
            self._prog = [ahora, 0, 0, "", ahora]
            self.fr_progreso.grid(row=2, column=0, columnspan=3, sticky="we", pady=(10, 0))
            self.after(1000, self._tic)
        p = self._prog
        p[1], p[2], p[4] = hechos, max(total, 1), ahora
        p[3] = texto or p[3]
        self.barra.config(maximum=p[2], value=hechos)
        self.lbl_progreso.config(text=f"Paso {min(hechos + 1, p[2])} de {p[2]}" + (f" · {p[3]}" if p[3] else ""))
        self._mostrar_falta()

    def _segundos_por_paso(self) -> float:
        """Lo que viene tardando esta carga; antes del primer paso, lo que tardaron las anteriores."""
        import time
        inicio, hechos = self._prog[0], self._prog[1]
        if hechos:
            return (time.time() - inicio) / hechos
        return float(self.app.cfg.get("seg_por_paso") or 20)

    def _mostrar_falta(self):
        import time
        if not self._prog:
            return
        inicio, hechos, total, _t, ultimo = self._prog
        falta = self._segundos_por_paso() * (total - hechos)
        if hechos:  # entre un paso y otro, la cuenta regresiva baja sola
            falta -= min(time.time() - ultimo, self._segundos_por_paso() * 0.9)
        self.lbl_falta.config(text=f"{int(hechos / total * 100)} % · " + _tiempo_restante(falta))

    def _tic(self):
        if self._prog:
            self._mostrar_falta()
            self.after(1000, self._tic)

    def _fin_progreso(self):
        """Terminó la carga: se guarda cuánto tardó cada paso (para estimar mejor la próxima vez)."""
        import time
        if not self._prog:
            return
        inicio, hechos, total, _t, _u = self._prog
        self._prog = None
        self.fr_progreso.grid_forget()
        if hechos >= 2:
            seg = (time.time() - inicio) / hechos
            previo = float(self.app.cfg.get("seg_por_paso") or seg)
            self.app.cfg["seg_por_paso"] = round(previo * 0.5 + seg * 0.5, 1)
            try:
                from . import config
                config.guardar_config(self.app.cfg)
            except OSError:
                pass

    def _paso_elegido(self):
        paso = self.v_paso.get()
        for valor, b in self.botones_paso.items():
            sel = valor == paso
            b.config(bg=estilo.MARCA if sel else estilo.SUPERFICIE, fg="white" if sel else estilo.TEXTO,
                     font=estilo.LETRA_NEGRITA if sel else estilo.LETRA)
        if paso == "pago":
            self.fr_pago.grid(row=1, column=1, columnspan=2, sticky="w", pady=(10, 0))
        else:
            self.fr_pago.grid_forget()

    # ---------- lectura (en segundo plano: la ventana no se traba) ----------
    def _agregar(self):
        rutas = filedialog.askopenfilenames(parent=self, title="Facturas de proveedores", filetypes=TIPOS_ARCHIVO)
        self._leer([[Path(r)] for r in rutas])

    def _agregar_hojas(self):
        rutas = filedialog.askopenfilenames(parent=self, title="Elegí TODAS las hojas de UNA factura",
                                            filetypes=TIPOS_ARCHIVO)
        if not rutas:
            return
        # El orden de las hojas es el del nombre del archivo (fotos del celular: el orden en que se sacaron)
        self._leer([sorted((Path(r) for r in rutas), key=lambda p: p.name.lower())])

    def _ya_esta(self, ruta: Path) -> bool:
        return any(Path(x) == ruta for fx in self.facts for x in (fx["f"].hojas or [fx["f"].archivo]))

    def _leer(self, grupos: list[list[Path]], reemplazar=None):
        grupos = [g for g in grupos if reemplazar or not any(self._ya_esta(r) for r in g)]
        if not grupos or self.leyendo:
            return
        self.leyendo = True
        for b in self.botones_leer:
            b.state(["disabled"])
        import time
        ahora = time.time()
        self._lect = {"inicio": ahora, "n": len(grupos), "i": 0, "nombre": "", "etapa": "preparando",
                      "desde": ahora, "ia_desde": None, "seg_ia": []}
        self.fr_lectura.pack(fill="x", after=self.barra_botones)
        self._tic_lectura()
        cfg = dict(self.app.cfg)
        threading.Thread(target=self._leer_en_hilo, args=(grupos, cfg, reemplazar, self.app.maestros, self.app.ocs),
                         daemon=True).start()
        self.after(150, self._recibir_lecturas)

    def _separar(self, grupos, reemplazar):
        """Un solo PDF con varias hojas puede traer la factura y la nota de crédito juntas: se separan."""
        res = []
        for g in grupos:
            if reemplazar or len(g) != 1 or g[0].suffix.lower() != ".pdf":
                res.append(g)
                continue
            self.cola_lectura.put(("leyendo", f"Revisando si {g[0].name} trae más de un comprobante…"))
            try:
                partes = facturas.separar_comprobantes(g[0])
            except Exception:
                partes = [g[0]]
            if len(partes) > 1:
                for p in partes:  # las partes vienen del mismo archivo de Drive
                    if g[0] in self.origen_drive:
                        self.origen_drive[p] = self.origen_drive[g[0]]
                self.cola_lectura.put(("leyendo", f"{g[0].name} trae {len(partes)} comprobantes: se leen por separado."))
            res += [[p] for p in partes]
        return res

    def _leer_en_hilo(self, grupos, cfg, reemplazar, maestros, ocs):
        grupos = self._separar(grupos, reemplazar)
        for n, hojas in enumerate(grupos, 1):
            nombre = hojas[0].name + (f" (+{len(hojas) - 1} hojas)" if len(hojas) > 1 else "")
            etapa = lambda e, i=n - 1: self.cola_lectura.put(("etapa", (i, len(grupos), nombre, e)))  # noqa: E731
            ia.aviso = etapa
            etapa("preparando")
            try:
                f = facturas.leer(hojas, cfg, forzar_ia=True)
                if f.por_ia:
                    contador.sumar("lecturas")
            except ia.ErrorIA as e:
                if any(r.suffix.lower() != ".pdf" for r in hojas):
                    self.cola_lectura.put(("error", f"{hojas[0].name}: {e}"))
                    continue
                try:  # PDF: si la IA no está disponible, al menos el texto del PDF
                    f = facturas.leer_factura_hojas(hojas)
                    f.avisos.append(f"No se pudo leer con IA ({e}): se leyó el texto del PDF.")
                except Exception as e2:
                    self.cola_lectura.put(("error", f"{hojas[0].name}: {e} / {e2}"))
                    continue
            except Exception as e:
                self.cola_lectura.put(("error", f"{hojas[0].name}: {e}"))
                continue
            etapa("comparando")
            try:  # comparar con 700 productos y miles de OC lleva su tiempo: acá, no en la ventana
                a = facturas.asociar(f, maestros, ocs)
            except Exception:
                a = None
            self.cola_lectura.put(("leida", (f, a, reemplazar)))
            etapa("lista")
        ia.aviso = lambda e: None
        self.cola_lectura.put(("fin", None))

    def _recibir_lecturas(self):
        errores, fin = [], False
        try:
            while True:
                tipo, dato = self.cola_lectura.get_nowait()
                if tipo == "leyendo":
                    if self._lect:
                        self._lect["nota"] = dato
                elif tipo == "etapa":
                    self._etapa_lectura(*dato)
                elif tipo == "error":
                    errores.append(dato)
                elif tipo == "leida":
                    f, asoc, reemplazar = dato
                    if reemplazar is not None and reemplazar in self.facts:
                        i = self.facts.index(reemplazar)
                        self.facts.remove(reemplazar)
                        if self._sumar(f, asoc):
                            self.facts.insert(i, self.facts.pop())  # en el mismo lugar de la lista
                        else:
                            self.facts.insert(i, reemplazar)
                            errores.append(f"Se leyó {f.numero_erp}, que ya está en la lista.")
                    elif not self._sumar(f, asoc):
                        errores.append(f"{Path(f.archivo).name}: esa factura ya está en la lista")
                    self._vincular_ncs()
                    self._pintar()
                    if not self.tabla.selection() or reemplazar is not None:
                        self.tabla.selection_set(f.id)
                        self.tabla.see(f.id)
                elif tipo == "fin":
                    fin = True
        except queue.Empty:
            pass
        if errores:
            messagebox.showwarning("Facturas", "No se pudieron leer:\n\n" + "\n".join(errores), parent=self)
        if fin:
            self.leyendo = False
            self._fin_lectura()
            for b in self.botones_leer:
                b.state(["!disabled"])
        else:
            self.after(150, self._recibir_lecturas)

    # ---------- barra de lectura ----------
    # Cuánto de cada factura representa cada etapa (esperar a la IA es lo que más tarda)
    _ETAPAS = {"preparando": (0.0, "preparando"), "imagenes": (0.08, "preparando las imágenes"),
               "ia": (0.2, "leyendo con IA"), "revisando": (0.85, "revisando lo que leyó la IA"),
               "comparando": (0.9, "buscando proveedor y productos"), "lista": (1.0, "lista")}

    def _etapa_lectura(self, i: int, n: int, nombre: str, etapa: str):
        import time
        lect = self._lect
        if lect is None:
            return
        ahora = time.time()
        if etapa == "ia":
            lect["ia_desde"] = ahora
        elif lect.get("ia_desde") and etapa in ("revisando", "comparando", "lista"):
            lect["seg_ia"].append(ahora - lect["ia_desde"])
            lect["ia_desde"] = None
        lect.update(i=i, n=n, nombre=nombre, etapa=etapa, desde=ahora, nota="")  # el aviso de separar ya pasó
        self._pintar_lectura()

    def _fraccion_lectura(self) -> float:
        """Cuántas facturas lleva leídas (con decimales: en qué parte de la actual va)."""
        import time
        lect = self._lect
        base, _t = self._ETAPAS.get(lect["etapa"], (0.0, ""))
        if lect["etapa"] == "ia":  # mientras espera a la IA, avanza solo según lo que suele tardar
            seg_ia = (sum(lect["seg_ia"]) / len(lect["seg_ia"]) if lect["seg_ia"]
                      else float(self.app.cfg.get("seg_ia") or 15))
            base += 0.65 * min(0.95, (time.time() - lect["desde"]) / max(seg_ia, 1))
        return min(lect["n"], lect["i"] + base)

    def _pintar_lectura(self):
        import time
        lect = self._lect
        if lect is None:
            return
        hecho, n = self._fraccion_lectura(), max(lect["n"], 1)
        transcurrido = time.time() - lect["inicio"]
        por_factura = (transcurrido / hecho if hecho >= 0.3
                       else float(self.app.cfg.get("seg_por_factura") or 20))
        self.barra_lectura.config(value=int(hecho / n * 1000))
        self.lbl_lectura_falta.config(text=f"{int(hecho / n * 100)} % · " + _tiempo_restante(por_factura * (n - hecho)))
        texto = (f"Leyendo {min(lect['i'] + 1, n)} de {n}" + (f" · {lect['nombre']}" if lect["nombre"] else "")
                 + f": {self._ETAPAS.get(lect['etapa'], (0, lect['etapa']))[1]}…")
        if lect.get("nota"):
            texto += f"   ({lect['nota']})"
        self.lbl_lectura.config(text=texto)

    def _tic_lectura(self):
        if self._lect is not None:
            self._pintar_lectura()
            self.after(250, self._tic_lectura)

    def _fin_lectura(self):
        """Terminó de leer: se guarda cuánto tardó (para estimar mejor la próxima vez)."""
        import time
        lect, self._lect = self._lect, None
        self.fr_lectura.pack_forget()
        if not lect or not lect["n"]:
            return
        cfg = self.app.cfg
        seg = (time.time() - lect["inicio"]) / lect["n"]
        cfg["seg_por_factura"] = round(float(cfg.get("seg_por_factura") or seg) * 0.5 + seg * 0.5, 1)
        if lect["seg_ia"]:
            seg_ia = sum(lect["seg_ia"]) / len(lect["seg_ia"])
            cfg["seg_ia"] = round(float(cfg.get("seg_ia") or seg_ia) * 0.5 + seg_ia * 0.5, 1)
        try:
            from . import config
            config.guardar_config(cfg)
        except OSError:
            pass

    def _sumar(self, f, a: dict | None = None) -> bool:
        """Agrega una factura ya leída con lo que propone para proveedor, centro y productos."""
        if any(fx["f"].id == f.id for fx in self.facts):
            return False
        a = a or facturas.asociar(f, self.app.maestros, self.app.ocs)
        lineas = []
        for it in a["items"]:
            unidad = it["unidad"] or (self.arts.get(it["producto"]) or {}).get("unidad") or "UNIDAD"
            lineas.append({"producto": it["producto"], "categoria": it["categoria"], "unidad": unidad,
                           "nuevo": False, "conf": f"{it['confianza']}% · {it['fuente']}",
                           "alternativas": it["alternativas"]})
        self.facts.append({"f": f, "asoc": a, "prov": a["proveedor"], "prov_nuevo": None,
                           "centro": a["centro"], "lineas": lineas, "estado": "", "ok": False,
                           "cargando": False, "destino": None,
                           "oc_existente": next((c["id"] for c in a["ocs_abiertas"] if c.get("propuesta")), None),
                           "drive": [self.origen_drive[h] for h in (f.hojas or [f.archivo]) if h in self.origen_drive],
                           "drive_movido": False})
        return True

    def agregar_desde_arca(self, con_pdf: list, sin_pdf: list):
        """Desde el Cruce con ARCA: las de PDF se leen con IA; las demás entran con los datos de ARCA."""
        errores = []
        for f in sin_pdf:
            if not self._sumar(f):
                errores.append(f"{f.numero_erp} ({f.razon_social}): ya está en la lista")
        if sin_pdf:
            self._vincular_ncs()
            self._pintar()
            self.tabla.selection_set(sin_pdf[-1].id)
            self.tabla.see(sin_pdf[-1].id)
        if errores:
            messagebox.showinfo("Facturas", "\n".join(errores), parent=self)
        if con_pdf:
            self._leer([[ruta] for ruta, _c in con_pdf])

    # ---------- Google Drive ----------
    def drive(self):
        from . import drive
        if self._drive is None:
            self._drive = drive.Drive(self.app.cfg)
        return self._drive

    def ids_drive_en_lista(self) -> set:
        return {d[0] for fx in self.facts for d in fx["drive"]}

    def _desde_drive(self):
        from . import drive
        from .ventana_drive import DialogoDrive
        if not drive.Drive.configurado(self.app.cfg):
            messagebox.showinfo("Google Drive", "Primero conectá tu Google Drive y elegí la carpeta en "
                                                "⚙ Configuración › Google Drive.", parent=self)
            return
        if self.leyendo:
            messagebox.showinfo("Google Drive", "Esperá a que termine de leer las facturas.", parent=self)
            return
        DialogoDrive(self)

    def leer_desde_drive(self, grupos: list[list[Path]]):
        self._leer(grupos)

    def _mover_a_cargadas(self, lista: list[dict]):
        """Las facturas de «Por cargar» que quedaron cargadas pasan a «Cargadas» (en segundo plano)."""
        from . import drive
        subs = self.app.cfg.get("drive_subcarpetas") or {}
        mover = []
        for fx in lista:
            if fx["drive"] and not fx["drive_movido"]:
                fx["drive_movido"] = True
                mover += [(d, fx["f"].numero_erp) for d in fx["drive"] if d[1] == subs.get(drive.POR_CARGAR)]
        if not mover or not subs.get(drive.CARGADAS):
            return
        d, eventos = self.drive(), self.app.eventos

        def correr():
            for (fid, origen, nombre), numero in mover:
                try:
                    d.mover(fid, origen, subs[drive.CARGADAS])
                    eventos.put(("log", f"☁ {nombre} ({numero}) pasó a «Cargadas» en Drive."))
                except Exception as e:
                    eventos.put(("log", f"⚠ No se pudo mover {nombre} a «Cargadas» en Drive: {e}"))

        threading.Thread(target=correr, daemon=True).start()

    def _releer(self):
        fx = self._actual()
        if not fx:
            messagebox.showinfo("Facturas", "Elegí una factura de la lista.", parent=self)
            return
        if fx["ok"] or fx["cargando"]:
            messagebox.showinfo("Facturas", "Esa factura ya se cargó o se está cargando.", parent=self)
            return
        self._leer([[Path(h) for h in fx["f"].hojas] or [Path(fx["f"].archivo)]], reemplazar=fx)

    def _quitar(self):
        sel = set(self.tabla.selection())
        if any(fx["cargando"] for fx in self.facts if fx["f"].id in sel):
            messagebox.showinfo("Facturas", "No se pueden quitar facturas mientras se cargan.", parent=self)
            return
        self.facts = [fx for fx in self.facts if fx["f"].id not in sel]
        for fx in self.facts:  # NC que iban con una factura que se quitó
            if fx["destino"] and fx["destino"][0] == "factura" and fx["destino"][1] in sel:
                fx["destino"] = None
        self._pintar()

    # ---------- notas de crédito ----------
    def _ncs_de(self, fx) -> list[dict]:
        """Notas de crédito de la lista que van con esta factura."""
        return [n for n in self.facts if n["f"].es_nc and n["destino"] == ("factura", fx["f"].id)]

    def _vincular_ncs(self):
        """Una NC sin destino va sola con la factura del mismo proveedor si hay una sola en la lista."""
        for n in self.facts:
            if not n["f"].es_nc or n["destino"] or n["ok"] or n["cargando"]:
                continue
            candidatas = [fx for fx in self.facts if not fx["f"].es_nc and not fx["ok"]
                          and fx["f"].cuit_emisor == n["f"].cuit_emisor]
            if len(candidatas) == 1:
                n["destino"] = ("factura", candidatas[0]["f"].id)

    def _destinos(self, fx) -> list[tuple[str, tuple]]:
        """Opciones para una NC: facturas del mismo proveedor en la lista y OC del ERP que todavía la aceptan."""
        f = fx["f"]
        ops = [(f"Factura {o['f'].numero} · {pesos(o['f'].total)} (de esta lista, se cargan juntas)",
                ("factura", o["f"].id))
               for o in self.facts if not o["f"].es_nc and not o["ok"]
               and (o["f"].cuit_emisor == f.cuit_emisor or (fx["prov"] and o["prov"] == fx["prov"]))]
        ocs = sorted((o for o in self.app.ocs if fx["prov"] and o["proveedor"] == fx["prov"]
                      and self._oc_acepta_nc(o)), key=lambda o: o["fechaEmision"], reverse=True)
        ops += [(f"{o['numero']} · {o['fechaEmision']} · {o['estado']} · "
                 + (f"facturado {pesos(o['facturaMonto'])}" if o["nFacturas"] else
                    f"sin factura todavía, {pesos(o['total'])} (la NC queda guardada hasta que la tenga)")
                 + (f" · {', '.join(o['nrosFactura'])}" if o["nrosFactura"] else ""), ("oc", o["id"]))
                for o in ocs]
        return ops

    # ---------- OC ya cargadas sin factura ----------
    def _ocs_abiertas(self, fx) -> list[dict]:
        """OC del proveedor sin factura, sin las que otra factura de la lista ya va a completar."""
        if fx["f"].es_nc or not fx["prov"] or fx["asoc"]["duplicada"]:
            return []
        tomadas = {o["oc_existente"] for o in self.facts if o is not fx and o.get("oc_existente") and not o["ok"]}
        return [c for c in facturas.ocs_sin_factura(fx["f"], fx["prov"], [l["producto"] for l in fx["lineas"]],
                                                    self.app.ocs, fx["centro"]) if c["id"] not in tomadas]

    @staticmethod
    def _texto_oc(c) -> str:
        partes = [c["numero"], c["fecha"].strftime("%d/%m/%Y") if c["fecha"] else "sin fecha", c["estado"] or "",
                  pesos(c["total"]) + ("" if c["dif"] < 0.005 else f" ({c['dif'] * 100:.0f}% de diferencia)")]
        if c["de"]:
            partes.append(f"{c['iguales']} de {c['de']} productos iguales")
        if c["centro"]:
            partes.append(f"centro {c['centro']}" + (" ⚠ distinto" if c["centro_distinto"] else ""))
        if c["otra"]:
            partes.append("la cargó la app para otro comprobante")
        return ("★ " if c.get("propuesta") else "") + " · ".join(p for p in partes if p)

    NUEVA_OC = "Crear una OC nueva"

    def _oc_elegida(self):
        fx = self._actual()
        if not self._editable(fx):
            return
        elegida = self.v_oc.get()
        fx["oc_existente"] = next((c["id"] for c in self._ocs_abiertas(fx) if self._texto_oc(c) == elegida), None)
        self._pintar()

    @staticmethod
    def _oc_acepta_nc(o) -> bool:
        """Ahora (Recibida/Facturada) o más adelante (sin pago todavía: queda guardada)."""
        est = (o.get("estado") or "").lower()
        return o["estado"] in ESTADOS_CON_NC or (not o.get("pagos") and "anul" not in est and "cancel" not in est)

    def _oc(self, oc_id):
        return next((o for o in self.app.ocs if o["id"] == oc_id), None)

    def _destino_elegido(self):
        fx = self._actual()
        if not self._editable(fx):
            return
        fx["destino"] = dict(self._destinos(fx)).get(self.v_destino.get())
        self._pintar()

    @staticmethod
    def _nc_para_erp(fx) -> dict:
        f = fx["f"]
        return {"numero": f.numero_erp, "fecha": f.fecha.isoformat(), "neto": f.neto,
                "alicuota": max(f.iva, key=f.iva.get) if f.iva else 0.0, "iva": f.iva_total, "otros": f.otros,
                "total": f.total, "archivo": f.archivo}

    # ---------- estado ----------
    def _problemas(self, fx) -> tuple[list[str], bool]:
        """(problemas, bloquea). Bloquea = no se puede cargar hasta resolverlo."""
        f, prob = fx["f"], []
        if fx["asoc"]["duplicada"]:
            return [f"ya está cargada en la {fx['asoc']['duplicada']}"], True
        if not fx["prov"]:
            prob.append("falta el proveedor")
        if f.es_nc:
            destino = fx["destino"]
            if not destino:
                prob.append("elegí con qué factura u OC va")
            elif destino[0] == "factura" and not any(o["f"].id == destino[1] for o in self.facts):
                prob.append("la factura elegida ya no está en la lista")
            elif destino[0] == "oc":
                oc = self._oc(destino[1])
                if not oc or not self._oc_acepta_nc(oc):
                    prob.append("esa OC ya no acepta notas de crédito (tiene pago registrado)")
            bloq = [a for a in f.avisos if any(b in a for b in BLOQUEAN_NC)]
            return prob + bloq, bool(prob or bloq)
        for n in self._ncs_de(fx):
            p, b = self._problemas(n)
            if b:
                prob.append(f"la {n['f'].numero_erp} que va con esta factura: " + " · ".join(p))
        if fx.get("oc_existente") and fx["oc_existente"] not in {c["id"] for c in self._ocs_abiertas(fx)}:
            prob.append("la OC elegida ya tiene factura o ya no está: elegí otra o «Crear una OC nueva»")
        if not fx["centro"]:
            prob.append(f"falta el centro (la factura está a nombre de «{f.receptor}»)" if f.receptor
                        else "falta el centro")
        sin = sum(1 for l in fx["lineas"] if not l["producto"])
        if sin:
            prob.append(f"{sin} ítem(s) sin producto")
        bloq = [a for a in f.avisos if any(b in a for b in BLOQUEAN)]
        return prob + bloq, bool(prob or bloq)

    def _texto_estado(self, fx) -> tuple[str, str]:
        if fx["ok"] or fx["cargando"] or fx["estado"].startswith("❌"):
            return fx["estado"], "ok" if fx["ok"] else "revisar"
        prob, bloquea = self._problemas(fx)
        if fx["asoc"]["duplicada"]:
            return "⛔ " + prob[0], "no"
        if bloquea:
            return "⚠ " + " · ".join(prob), "revisar"
        if fx["f"].es_nc:
            tipo, ref = fx["destino"]
            if tipo == "factura":
                fac = next(o for o in self.facts if o["f"].id == ref)
                return f"↩ Va con la factura {fac['f'].numero} (se carga junto con ella)", "lista"
            oc = self._oc(ref)
            if oc["estado"] not in ESTADOS_CON_NC:
                return (f"Lista: queda guardada para la {oc['numero']} y se agrega sola cuando le cargues la "
                        "factura", "lista")
            return f"Lista para cargar en la {oc['numero']}", "lista"
        altas = (1 if fx["prov_nuevo"] else 0, sum(1 for l in fx["lineas"] if l["nuevo"]))
        extra = f" · altas: {altas[0]} proveedor, {altas[1]} producto(s)" if any(altas) else ""
        if fx.get("oc_existente"):
            oc = self._oc(fx["oc_existente"])
            return (f"Lista para completar la {oc['numero'] if oc else 'OC elegida'} (ya estaba la orden)" + extra,
                    "lista")
        abiertas = self._ocs_abiertas(fx)
        if abiertas:
            extra += (f" · ⚠ el proveedor tiene {len(abiertas)} OC sin factura: "
                      + ", ".join(c["numero"] for c in abiertas[:3]) + ("…" if len(abiertas) > 3 else "")
                      + " (elegila arriba si es una de esas)")
        extra += "".join(f" · con {n['f'].numero_erp} (−{pesos(n['f'].total)})" for n in self._ncs_de(fx))
        return "Lista para cargar" + extra, "lista"

    def _se_carga_sola(self, fx) -> bool:
        """Lo que se carga como tarea propia: facturas y NC a una OC del ERP (las NC con factura van con ella)."""
        return not fx["f"].es_nc or bool(fx["destino"] and fx["destino"][0] == "oc")

    def _a_pagar(self, fx) -> float:
        return fx["f"].total - sum(n["f"].total for n in self._ncs_de(fx)) if not fx["f"].es_nc else -fx["f"].total

    def _pintar(self):
        sel = self.tabla.selection()
        self.tabla.delete(*self.tabla.get_children())
        for fx in self.facts:
            valores, tag = self._fila(fx)
            self.tabla.insert("", "end", iid=fx["f"].id, tags=(tag,), values=valores)
        self.tabla.selection_set([i for i in sel if self.tabla.exists(i)])
        self._pintar_resumen()
        if self.facts:
            self.lbl_vacia.place_forget()
        else:
            self.lbl_vacia.place(relx=0.5, rely=0.55, anchor="center")
        self._mostrar()

    def _fila(self, fx) -> tuple[tuple, str]:
        f = fx["f"]
        txt, tag = self._texto_estado(fx)
        nombre = (("☁ " + fx["drive"][0][2]) if fx["drive"] else Path(f.hojas[0] if f.hojas else f.archivo).name)
        nombre += f" (+{len(f.hojas) - 1})" if f.hojas else ""
        return (nombre, (fx["prov"] or "—") + (" (nuevo)" if fx["prov_nuevo"] else ""), f.numero_erp,
                f.fecha.strftime("%d/%m/%Y") if f.fecha else "", ("−" if f.es_nc else "") + pesos(f.total),
                fx["centro"] or "—", txt), tag

    def _pintar_resumen(self):
        listas = [fx for fx in self.facts if self._texto_estado(fx)[1] == "lista" and self._se_carga_sola(fx)]
        self.lbl_resumen.config(text=f"{len(self.facts)} en la lista · {len(listas)} lista(s) para cargar · "
                                     f"{pesos(sum(self._a_pagar(fx) for fx in listas))}"
                                if self.facts else "Todavía no agregaste facturas.")

    def _pintar_filas(self, lista: list[dict]):
        """Solo esas filas (durante la carga cada paso cambia una sola: no se redibuja todo)."""
        for fx in lista:
            if self.tabla.exists(fx["f"].id):
                valores, tag = self._fila(fx)
                self.tabla.item(fx["f"].id, values=valores, tags=(tag,))
        self._pintar_resumen()

    def _actual(self):
        sel = self.tabla.selection()
        return next((fx for fx in self.facts if fx["f"].id == sel[0]), None) if sel else None

    def _mostrar(self):
        fx = self._actual()
        self.items.delete(*self.items.get_children())
        self.fr_nc.grid_forget()
        self.fr_oc.grid_forget()
        if not fx:
            for lbl in (self.lbl_emisor, self.lbl_importes, self.lbl_avisos):
                lbl.config(text="")
            self.lbl_receptor.grid_forget()
            self.lbl_emisor.config(text="Elegí una factura de la lista para ver el detalle.")
            self.v_prov.set("")
            self.v_centro.set("")
            return
        f = fx["f"]
        if f.es_nc:
            ops = self._destinos(fx)
            self.cb_destino["values"] = [t for t, _ in ops] or ["(no hay facturas ni OC abiertas de este proveedor)"]
            self.v_destino.set(next((t for t, d in ops if d == fx["destino"]), ""))
            self.fr_nc.grid(row=4, column=0, sticky="we", pady=(6, 0))
        else:
            abiertas = self._ocs_abiertas(fx)
            if abiertas or fx.get("oc_existente"):
                ops = [self.NUEVA_OC] + [self._texto_oc(c) for c in abiertas]
                self.cb_oc["values"] = ops
                self.v_oc.set(next((self._texto_oc(c) for c in abiertas if c["id"] == fx.get("oc_existente")),
                                   self.NUEVA_OC))
                self.fr_oc.grid(row=4, column=0, sticky="we", pady=(6, 0))
        a_nombre = f"a nombre de «{f.receptor or 'sin nombre'}»" + (f" ({f.cuit_receptor})" if f.cuit_receptor else "")
        if fx["centro"]:
            self.lbl_receptor.grid_forget()
        else:
            self.lbl_receptor.config(text=f"⚠ Elegí el centro: la factura está {a_nombre}, que no es un centro "
                                          "conocido.")
            self.lbl_receptor.grid(row=3, column=0, sticky="we", pady=(4, 0))
        self.lbl_emisor.config(text=("NOTA DE CRÉDITO · " if f.es_nc else "")
                               + f"{f.fantasia or f.razon_social or 'Emisor sin nombre'} · {f.numero}")
        hojas = f" · {len(f.hojas)} hojas" if f.hojas else ""
        self.lbl_importes.config(text=f"CUIT {f.cuit_emisor or '—'} · "
                                      f"{f.fecha.strftime('%d/%m/%Y') if f.fecha else 'sin fecha'} · "
                                      + (f"{a_nombre} · " if fx["centro"] else "")
                                      + (f"descuento −{pesos(f.desc_general)} · " if f.desc_general else "") +
                                      f"neto {pesos(f.neto)} + IVA {pesos(f.iva_total)} + otros {pesos(f.otros)} "
                                      f"= {pesos(f.total)}" + hojas)
        self.lbl_avisos.config(text="\n".join("• " + a for a in f.avisos))
        self.v_prov.set(fx["prov"] or "")
        self.v_centro.set(fx["centro"] or "")
        for i, (it, l) in enumerate(zip(f.items, fx["lineas"])):
            tag = "falta" if not l["producto"] or it.dudoso else "nuevo" if l["nuevo"] else ""
            desc = " + ".join(([f"{it.bonif:g}%".replace(".", ",")] if it.bonif else [])
                              + ([f"{f.desc_general_pct:.1f}% gral.".replace(".", ",", 1)] if f.desc_general_pct
                                 else [])) or "—"
            self.items.insert("", "end", iid=str(i), tags=(tag,), values=(
                ("⚠ " if it.dudoso else "") + it.descripcion, f"{it.cantidad:g}", pesos(it.precio), desc,
                pesos(it.subtotal),
                (l["producto"] or "⚠ elegir…") + (" (nuevo)" if l["nuevo"] else ""), l["categoria"] or "",
                l["unidad"] or "", l["conf"]))

    # ---------- edición ----------
    def _editable(self, fx) -> bool:
        if fx and (fx["ok"] or fx["cargando"]):
            messagebox.showinfo("Facturas", "Esta factura ya se cargó o se está cargando.", parent=self)
            return False
        return bool(fx)

    def _prov_elegido(self):
        fx = self._actual()
        if not self._editable(fx):
            return
        fx["prov"], fx["prov_nuevo"] = self.v_prov.get(), None
        if fx["f"].es_nc and fx["destino"] and fx["destino"][0] == "oc":
            fx["destino"] = None  # la OC elegida era de otro proveedor
        fx["oc_existente"] = next((c["id"] for c in self._ocs_abiertas(fx) if c.get("propuesta")), None)
        self._pintar()

    def _centro_elegido(self):
        fx = self._actual()
        if not self._editable(fx):
            return
        centro = self.v_centro.get()
        fx["centro"] = centro
        cuit = fx["f"].cuit_receptor
        if cuit:
            # Se recuerda para las próximas facturas a ese receptor, y se aplica a las de la lista que no tienen centro
            facturas.aprender_centro(cuit, centro)
            for otra in self.facts:
                if otra["f"].cuit_receptor == cuit and not otra["centro"] and not (otra["ok"] or otra["cargando"]):
                    otra["centro"] = centro
        self._pintar()

    def _nuevo_prov(self):
        fx = self._actual()
        if not self._editable(fx):
            return
        f = fx["f"]
        d = _DialogoProveedor(self, (f.fantasia or f.razon_social).upper(), f.razon_social, f.cuit_emisor,
                              fx["prov_nuevo"])
        self.wait_window(d)
        if d.resultado:
            if d.resultado["nombre"] in self.provs:
                messagebox.showinfo("Facturas", "Ese proveedor ya existe en el maestro: se usa el existente.",
                                    parent=self)
                fx["prov"], fx["prov_nuevo"] = d.resultado["nombre"], None
            else:
                fx["prov"], fx["prov_nuevo"] = d.resultado["nombre"], d.resultado
            self._pintar()

    def _elegir_producto(self):
        fx = self._actual()
        sel = self.items.selection()
        if not sel or not self._editable(fx):
            return
        i = int(sel[0])
        d = _DialogoProducto(self, fx["f"].items[i], fx["lineas"][i])
        self.wait_window(d)
        if d.resultado:
            it = fx["f"].items[i]
            cant, precio = d.resultado.pop("cantidad"), d.resultado.pop("precio")
            bonif = d.resultado.pop("bonif")
            if (cant, precio, bonif) != (it.cantidad, it.precio, it.bonif) or it.dudoso:
                # Corregido o confirmado a mano: se recalcula el importe y se vuelven a validar las cuentas
                it.cantidad, it.precio, it.bonif, it.dudoso = cant, precio, bonif, False
                # con su bonificación y su parte del descuento general de la factura
                it.subtotal = round(cant * precio * (1 - it.bonif / 100) * (1 - fx["f"].desc_general_pct / 100), 2)
                facturas.revalidar(fx["f"])
            fx["lineas"][i].update(d.resultado)
            self._pintar()

    def _descuento_general(self):
        fx = self._actual()
        if not self._editable(fx):
            return
        f = fx["f"]
        if f.es_nc:
            messagebox.showinfo("Descuento", "En las notas de crédito solo cuentan los importes.", parent=self)
            return
        d = _DialogoDescuento(self, f)
        self.wait_window(d)
        if d.resultado is not None:
            facturas.recalcular_descuentos(f, d.resultado)
            facturas.revalidar(f)
            self._pintar()

    # ---------- carga ----------
    def _cargar(self):
        if self.app.ocupado:
            messagebox.showinfo("Facturas", "Hay otra carga en curso, esperá a que termine.", parent=self)
            return
        todas = [fx for fx in self.facts if self._texto_estado(fx)[1] == "lista" and self._se_carga_sola(fx)]
        listas = [fx for fx in todas if not fx["f"].es_nc]
        ncs_oc = [fx for fx in todas if fx["f"].es_nc]
        if not todas:
            messagebox.showinfo("Facturas", "No hay facturas listas para cargar.", parent=self)
            return
        paso = self.v_paso.get()
        con_nc_guardada = paso in ("orden", "recepcion") and any(self._ncs_de(fx) for fx in listas)
        completar = [fx for fx in listas if fx.get("oc_existente")]
        if paso == "orden" and completar:
            messagebox.showerror("Facturas", "Elegiste completar una OC que ya está en el ERP ("
                                 + ", ".join(self._oc(fx["oc_existente"])["numero"] for fx in completar
                                             if self._oc(fx["oc_existente"]))
                                 + ").\nPara agregarle la factura elegí «Hasta la factura» o «Factura y pago» "
                                 "en Cargar hasta.", parent=self)
            return
        fpago = None
        if paso == "pago":
            try:
                fpago = parse_fecha(self.v_fpago.get())
            except ValueError:
                messagebox.showerror("Facturas", "La fecha de pago tiene que ser dd/mm/aaaa.", parent=self)
                return
        altas_p = [fx["prov_nuevo"]["nombre"] for fx in listas if fx["prov_nuevo"]]
        altas_a = sorted({l["producto"] for fx in listas for l in fx["lineas"] if l["nuevo"]})
        que = {"orden": "SOLO LA ORDEN (sin recepción, factura ni pago)",
               "recepcion": "la orden y la recepción (sin factura ni pago)",
               "factura": "orden, recepción y factura (sin pago)",
               "pago": f"orden, recepción, factura y PAGO ({self.v_medio.get()} el {fpago:%d/%m/%Y})" if fpago else ""}
        texto = ""
        if listas:
            texto += (f"Se van a cargar {len(listas)} factura(s) por {pesos(sum(self._a_pagar(fx) for fx in listas))}"
                      + (" (ya restadas las notas de crédito)" if any(self._ncs_de(fx) for fx in listas) else "")
                      + f":\n{que[paso]}.\n\n"
                      + "\n".join(f"• {fx['prov']} · {fx['f'].numero} · {pesos(fx['f'].total)}"
                                  + (f"  → completa la {self._oc(fx['oc_existente'])['numero']}"
                                     if fx.get("oc_existente") and self._oc(fx["oc_existente"]) else "")
                                  + "".join(f"\n     ↩ {n['f'].numero_erp} · −{pesos(n['f'].total)}"
                                            for n in self._ncs_de(fx)) for fx in listas[:12])
                      + ("\n…" if len(listas) > 12 else ""))
        if ncs_oc:
            texto += (("\n\n" if listas else "") + "Notas de crédito a OC que ya están en el ERP:\n"
                      + "\n".join(f"• {fx['prov']} · {fx['f'].numero_erp} · −{pesos(fx['f'].total)} → "
                                  f"{self._oc(fx['destino'][1])['numero']}" for fx in ncs_oc))
        if con_nc_guardada:
            texto += ("\n\nLas notas de crédito necesitan la factura en la OC: quedan guardadas y se agregan "
                      "solas cuando cargues la factura de esa OC (Hasta la factura o Factura y pago).")
        if any(self._oc(fx["destino"][1])["estado"] not in ESTADOS_CON_NC for fx in ncs_oc):
            texto += ("\n\nLas NC a OC que todavía no tienen factura quedan guardadas y se agregan solas cuando "
                      "se cargue la factura de esa OC.")
        if altas_p or altas_a:
            texto += "\n\nSe dan de alta en el maestro:\n" + "\n".join(
                [f"• Proveedor {n}" for n in altas_p] + [f"• Producto {n}" for n in altas_a])
        # QR de ARCA: no bloquea (hay facturas sin QR), pero se avisa antes de cargar
        sin_qr = [fx for fx in listas if not fx["f"].qr]
        qr_distinto = [fx for fx in listas
                       if fx["f"].qr and abs(float(fx["f"].qr.get("importe", 0)) - fx["f"].total) > 1]
        if sin_qr or qr_distinto:
            texto += ("\n\n⚠ Revisá contra ARCA (se cargan igual si confirmás):\n"
                      + "\n".join([f"• {fx['prov']} · {fx['f'].numero}: no tiene QR de ARCA (o no se pudo leer)"
                                   for fx in sin_qr]
                                  + [f"• {fx['prov']} · {fx['f'].numero}: el QR de ARCA dice "
                                     f"{pesos(float(fx['f'].qr['importe']))} y la factura {pesos(fx['f'].total)}"
                                     for fx in qr_distinto]))
        if not messagebox.askyesno("Confirmar carga", texto + "\n\n¿Cargar?", parent=self):
            return
        plazos = {p["proveedor"]: p.get("plazo", 0) for p in self.app.maestros["proveedores_det"]}
        tareas = []
        for fx in listas:
            f = fx["f"]
            plazo = fx["prov_nuevo"]["plazo"] if fx["prov_nuevo"] else plazos.get(fx["prov"], 0)
            # Sin cantidad (servicios, expensas): 1 × el importe, así la OC no suma $0
            lineas = [{"categoria": l["categoria"], "producto": l["producto"], "unidad": l["unidad"],
                       "cantidad": it.cantidad if it.cantidad > 0 else 1,
                       "precio": round(it.subtotal / it.cantidad, 4) if it.cantidad > 0 else it.subtotal}
                      for it, l in zip(f.items, fx["lineas"])]
            mov = Movimiento(f.id, "FACTURA", 0, fx["centro"], f.fecha, f.total, f"{fx['prov']} {f.numero}")
            mp = {"fuente": "regla", "cargar": True, "proveedor": fx["prov"], "lineas": lineas,
                  "categoria": lineas[0]["categoria"], "producto": lineas[0]["producto"]}
            if fx.get("oc_existente"):
                mp["oc_id"] = fx["oc_existente"]  # la orden ya estaba: se completa esa OC
            comp = {"archivo": f.archivo, "numero": f.numero, "neto": f.neto,
                    "alicuota": max(f.iva, key=f.iva.get) if f.iva else 0.0, "iva": f.iva_total, "otros": f.otros,
                    "vencimiento": (f.fecha + timedelta(days=plazo)).isoformat(),
                    "ncs": [self._nc_para_erp(n) for n in self._ncs_de(fx)]}
            pago = {"registrar": paso == "pago", "medio": self.v_medio.get(), "nro": self.v_nro.get().strip(),
                    "fecha": (fpago or f.fecha).isoformat(), "hasta": "factura" if paso == "pago" else paso}
            altas_prod = [{"producto": l["producto"], "categoria": l["categoria"], "unidad": l["unidad"]}
                          for l in fx["lineas"] if l["nuevo"]]
            tareas.append({"mov": mov, "mp": mp, "comp": comp, "pago": pago, "alta_prov": fx["prov_nuevo"] and {
                "nombre": fx["prov_nuevo"]["nombre"], "razon": fx["prov_nuevo"]["razon"],
                "cuit": fx["prov_nuevo"]["cuit"], "plazo": fx["prov_nuevo"]["plazo"]}, "altas_prod": altas_prod})
            # Lo confirmado se aprende para la próxima factura de este proveedor
            facturas.aprender(f, fx["prov"], fx["centro"], [l["producto"] for l in fx["lineas"]])
            fx["cargando"], fx["estado"] = True, "⏳ en espera…"
            for n in self._ncs_de(fx):
                n["cargando"], n["estado"] = True, f"⏳ con la factura {f.numero}…"
        for fx in ncs_oc:
            f = fx["f"]
            tareas.append({"mov": Movimiento(f.id, "FACTURA", 0, fx["centro"], f.fecha, f.total,
                                             f"{fx['prov']} {f.numero_erp}"),
                           "oc_id": fx["destino"][1], "nc": self._nc_para_erp(fx)})
            fx["cargando"], fx["estado"] = True, "⏳ en espera…"
        self._pintar()
        self.b_cargar.state(["disabled"])
        self.app.ocupar(True)
        self.app.trabajador.pedidos.put(("facturas", (tareas, self.demo, self.app.registro)))

    def actualizar_item(self, mid: str, txt: str) -> bool:
        fx = next((x for x in self.facts if x["f"].id == mid), None)
        if not fx:
            return False
        fx["estado"], fx["ok"] = txt, txt.startswith("✅")
        if fx["ok"] and not fx.get("contada"):
            fx["contada"] = True
            contador.sumar("cargadas")
        for n in self._ncs_de(fx):  # las NC que van con la factura siguen su suerte
            n["ok"] = fx["ok"]
            n["estado"] = (f"✅ cargada con la factura · {txt[2:]}" if fx["ok"] else
                           f"❌ no quedó: falló la factura {fx['f'].numero}" if txt.startswith("❌") else
                           f"{txt} (con la factura {fx['f'].numero})")
        if fx["ok"]:
            self._mover_a_cargadas([fx] + self._ncs_de(fx))
        self._pintar_filas([fx] + self._ncs_de(fx))
        return True

    def terminado(self):
        self._fin_progreso()
        for fx in self.facts:
            fx["cargando"] = False
        self.b_cargar.state(["!disabled"])
        self._pintar()

    def quitar_cargadas(self):
        self.facts = [fx for fx in self.facts if not fx["ok"]]
        self._pintar()

    def recargar_maestros(self):
        """Proveedores y productos del ERP (al abrir y cada vez que se vuelven a traer del ERP)."""
        mae = self.app.maestros
        self.arts = {a["producto"]: a for a in mae["articulos"]}
        self.provs = sorted(set(mae["proveedores"]) | {p["proveedor"] for p in mae["proveedores_det"]})
        self.unidades = sorted(set(UNIDADES_BASE) | {a["unidad"] for a in mae["articulos"] if a["unidad"]})
        if hasattr(self, "cb_prov"):
            self.cb_prov["values"] = self.provs


class _Dialogo(tk.Toplevel):
    """Ventana chica centrada sobre la principal, con encabezado."""

    def __init__(self, padre, titulo: str):
        super().__init__(padre)
        self.title(titulo)
        self.transient(padre.winfo_toplevel())
        self.resultado = None
        self.configure(bg=estilo.FONDO)
        estilo.encabezado(self, titulo)
        self.cuerpo = ttk.Frame(self, padding=16)
        self.cuerpo.pack(fill="both", expand=True)

    def centrar(self):
        self.update_idletasks()
        p = self.master.winfo_toplevel()
        x = p.winfo_rootx() + (p.winfo_width() - self.winfo_width()) // 2
        y = p.winfo_rooty() + (p.winfo_height() - self.winfo_height()) // 3
        self.geometry(f"+{max(0, x)}+{max(0, y)}")
        self.grab_set()


class _DialogoDescuento(_Dialogo):
    """Descuento sobre el total de la factura, en % o en pesos (sin IVA en las facturas A)."""

    def __init__(self, padre, f):
        super().__init__(padre, "Descuento general")
        self.f = f
        self.base = sum(round(it.cantidad * it.precio * (1 - it.bonif / 100), 2) for it in f.items)
        c = self.cuerpo
        ttk.Label(c, text=f"Ítems con sus descuentos de renglón: {pesos(self.base)}", style="Negrita.TLabel").grid(
            row=0, column=0, columnspan=4, sticky="w")
        ttk.Label(c, text=f"Neto de la factura: {pesos(f.neto)}", style="Suave.TLabel").grid(
            row=1, column=0, columnspan=4, sticky="w", pady=(2, 10))
        self.v_pct = tk.StringVar(value=f"{f.desc_general_pct:.2f}".replace(".", ","))
        self.v_monto = tk.StringVar(value=f"{f.desc_general:.2f}".replace(".", ","))
        ttk.Label(c, text="Descuento %").grid(row=2, column=0, sticky="w")
        ttk.Entry(c, textvariable=self.v_pct, width=9).grid(row=2, column=1, sticky="w", padx=(6, 16))
        ttk.Label(c, text="o en pesos").grid(row=2, column=2, sticky="w")
        ttk.Entry(c, textvariable=self.v_monto, width=14).grid(row=2, column=3, sticky="w", padx=6)
        self.lbl = ttk.Label(c, style="Suave.TLabel")
        self.lbl.grid(row=3, column=0, columnspan=4, sticky="w", pady=(8, 0))
        b = ttk.Frame(c)
        b.grid(row=4, column=0, columnspan=4, sticky="e", pady=(12, 0))
        ttk.Button(b, text="Cancelar", command=self.destroy).pack(side="right")
        ttk.Button(b, text="Guardar", style="Principal.TButton", command=self._ok).pack(side="right", padx=6)
        ttk.Button(b, text="Que cierre con el neto", command=self._al_neto).pack(side="right", padx=6)
        self._ultimo = "pct"
        self.v_pct.trace_add("write", lambda *a: self._cambio("pct"))
        self.v_monto.trace_add("write", lambda *a: self._cambio("monto"))
        self._cambio("pct")
        self.centrar()

    def _pct(self) -> float:
        if self._ultimo == "monto":
            return facturas.num(self.v_monto.get() or "0") / self.base * 100 if self.base else 0.0
        return facturas.num(self.v_pct.get() or "0")

    def _cambio(self, cual):
        self._ultimo = cual
        try:
            pct = self._pct()
        except (ValueError, ZeroDivisionError):
            self.lbl.config(text="")
            return
        queda = self.base * (1 - pct / 100)
        dif = queda - self.f.neto
        self.lbl.config(text=f"Los ítems quedan en {pesos(queda)}"
                             + (" = el neto ✔" if abs(dif) <= 1 else f" (diferencia con el neto {pesos(dif)})"))

    def _al_neto(self):
        """El descuento que hace falta para que los ítems sumen el neto de la factura."""
        if self.base > 0:
            self.v_monto.set(f"{self.base - self.f.neto:.2f}".replace(".", ","))

    def _ok(self):
        try:
            pct = self._pct()
        except (ValueError, ZeroDivisionError):
            messagebox.showerror("Descuento", "Descuento inválido.", parent=self)
            return
        if not 0 <= pct < 100:
            messagebox.showerror("Descuento", "El descuento tiene que estar entre 0 y 99 %.", parent=self)
            return
        self.resultado = pct
        self.destroy()


class _DialogoProveedor(_Dialogo):
    def __init__(self, padre, nombre, razon, cuit, previo):
        super().__init__(padre, "Nuevo proveedor")
        previo = previo or {}
        self.v = {"nombre": tk.StringVar(value=previo.get("nombre", nombre)),
                  "razon": tk.StringVar(value=previo.get("razon", razon)),
                  "cuit": tk.StringVar(value=previo.get("cuit", cuit)),
                  "plazo": tk.StringVar(value=str(previo.get("plazo", 30)))}
        f = self.cuerpo
        f.columnconfigure(1, weight=1)
        for i, (t, k) in enumerate((("Nombre en el ERP", "nombre"), ("Razón social", "razon"), ("CUIT", "cuit"),
                                    ("Plazo de pago (días)", "plazo"))):
            ttk.Label(f, text=t).grid(row=i, column=0, sticky="w", padx=(0, 10))
            ttk.Entry(f, textvariable=self.v[k], width=38).grid(row=i, column=1, sticky="we", pady=3)
        ttk.Label(f, text="Se da de alta en el maestro recién al cargar la factura.", style="Suave.TLabel").grid(
            row=4, column=0, columnspan=2, sticky="w", pady=(8, 0))
        b = ttk.Frame(f)
        b.grid(row=5, column=0, columnspan=2, sticky="e", pady=(12, 0))
        ttk.Button(b, text="Cancelar", command=self.destroy).pack(side="right")
        ttk.Button(b, text="Guardar", style="Principal.TButton", command=self._ok).pack(side="right", padx=6)
        self.centrar()

    def _ok(self):
        nombre = self.v["nombre"].get().strip().upper()
        cuit = "".join(c for c in self.v["cuit"].get() if c.isdigit())
        try:
            plazo = int(self.v["plazo"].get())
        except ValueError:
            plazo = -1
        if not nombre or len(cuit) != 11 or plazo < 0:
            messagebox.showerror("Nuevo proveedor", "Completá nombre, CUIT de 11 dígitos y plazo en días.", parent=self)
            return
        self.resultado = {"nombre": nombre, "razon": self.v["razon"].get().strip(), "cuit": cuit, "plazo": plazo}
        self.destroy()


class _DialogoProducto(_Dialogo):
    def __init__(self, padre: PanelFacturas, item, linea):
        super().__init__(padre, "Producto del ítem")
        self.padre = padre
        mae = padre.app.maestros
        f = self.cuerpo
        f.columnconfigure(1, weight=1)
        f.rowconfigure(3, weight=1)
        ttk.Label(f, text=f"{item.descripcion}  ·  {pesos(item.subtotal)}", style="Negrita.TLabel",
                  wraplength=520).grid(row=0, column=0, columnspan=2, sticky="w")
        cp = ttk.Frame(f)
        cp.grid(row=1, column=0, columnspan=2, sticky="w", pady=(6, 10))
        self.v_cant = tk.StringVar(value=f"{item.cantidad:g}".replace(".", ","))
        self.v_precio = tk.StringVar(value=f"{item.precio:.2f}".replace(".", ","))
        self.v_bonif = tk.StringVar(value=f"{item.bonif:g}".replace(".", ","))
        self.desc_general = padre._actual()["f"].desc_general_pct if padre._actual() else 0.0
        ttk.Label(cp, text="Cantidad").pack(side="left")
        ttk.Entry(cp, textvariable=self.v_cant, width=9).pack(side="left", padx=(6, 16))
        ttk.Label(cp, text="Precio unitario").pack(side="left")
        ttk.Entry(cp, textvariable=self.v_precio, width=13).pack(side="left", padx=(6, 16))
        ttk.Label(cp, text="Descuento %").pack(side="left")
        e_bonif = ttk.Entry(cp, textvariable=self.v_bonif, width=7)
        e_bonif.pack(side="left", padx=6)
        estilo.ayuda(e_bonif, "Bonificación o descuento de este renglón (0 si no tiene).")
        self.lbl_sub = ttk.Label(cp, style="Suave.TLabel")
        self.lbl_sub.pack(side="left", padx=(10, 0))
        for v in (self.v_cant, self.v_precio, self.v_bonif):
            v.trace_add("write", lambda *a: self._subtotal())
        self._subtotal()
        self.v_modo = tk.StringVar(value="nuevo" if linea["nuevo"] else "existente")
        ex = ttk.Frame(f)
        ex.grid(row=2, column=0, columnspan=2, sticky="we")
        ex.columnconfigure(1, weight=1)
        ttk.Radiobutton(ex, text="Producto existente", variable=self.v_modo, value="existente",
                        command=self._modo).grid(row=0, column=0, sticky="w", padx=(0, 10))
        self.v_buscar = tk.StringVar()
        ent = ttk.Entry(ex, textvariable=self.v_buscar)
        ent.grid(row=0, column=1, sticky="we")
        ent.bind("<KeyRelease>", lambda e: self._filtrar())
        estilo.ayuda(ent, "Escribí parte del nombre para buscar.")
        marco = ttk.Frame(f)
        marco.grid(row=3, column=0, columnspan=2, sticky="nsew", pady=(4, 0))
        self.lista = tk.Listbox(marco, height=10, width=64, exportselection=False)
        sb = ttk.Scrollbar(marco, orient="vertical", command=self.lista.yview)
        self.lista.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.lista.pack(side="left", fill="both", expand=True)
        self.todos = sorted(padre.arts)
        self.sugeridos = [a for a in linea.get("alternativas", []) if a in padre.arts]
        if linea["producto"] and not linea["nuevo"]:
            self.sugeridos = [linea["producto"]] + [a for a in self.sugeridos if a != linea["producto"]]
        self._filtrar()
        if linea["producto"] in self.valores and not linea["nuevo"]:
            self.lista.selection_set(self.valores.index(linea["producto"]))
        ttk.Radiobutton(f, text="Producto nuevo (se da de alta en el maestro)", variable=self.v_modo, value="nuevo",
                        command=self._modo).grid(row=4, column=0, columnspan=2, sticky="w", pady=(12, 4))
        self.v_nombre = tk.StringVar(value=linea["producto"] if linea["nuevo"] else item.descripcion.upper())
        self.v_cat = tk.StringVar(value=linea["categoria"] if linea["nuevo"] else "")
        self.v_uni = tk.StringVar(value=linea["unidad"] if linea["nuevo"] else "UNIDAD")
        self.w_nuevo = []
        for i, (t, w) in enumerate((
                ("Nombre", ttk.Entry(f, textvariable=self.v_nombre)),
                ("Categoría", estilo.sugerencias(ttk.Combobox(f, textvariable=self.v_cat, values=sorted(mae["productos"])),
                                                 estricto=True)),
                ("Unidad", estilo.sugerencias(ttk.Combobox(f, textvariable=self.v_uni, values=padre.unidades,
                                                           width=14))))):
            ttk.Label(f, text=t).grid(row=5 + i, column=0, sticky="w", padx=(0, 10))
            w.grid(row=5 + i, column=1, sticky="we" if i < 2 else "w", pady=3)
            self.w_nuevo.append(w)
        if item.dudoso:
            ttk.Label(f, text="⚠ Leído con dudas: confirmá cantidad y precio con la factura.",
                      foreground=estilo.ROJO).grid(row=8, column=0, columnspan=2, sticky="w", pady=(8, 0))
        b = ttk.Frame(f)
        b.grid(row=9, column=0, columnspan=2, sticky="e", pady=(12, 0))
        ttk.Button(b, text="Cancelar", command=self.destroy).pack(side="right")
        ttk.Button(b, text="Guardar", style="Principal.TButton", command=self._ok).pack(side="right", padx=6)
        self._modo()
        self.centrar()

    def _subtotal(self):
        try:
            c, p, b = (facturas.num(v.get()) for v in (self.v_cant, self.v_precio, self.v_bonif))
            sub = c * p * (1 - b / 100) * (1 - self.desc_general / 100)
            self.lbl_sub.config(text=f"= subtotal {pesos(sub)}"
                                     + (" (con el descuento general)" if self.desc_general else ""))
        except (ValueError, ZeroDivisionError):
            self.lbl_sub.config(text="")

    def _filtrar(self):
        t = reglas.normalizar(self.v_buscar.get())
        if t:
            vals = [p for p in self.todos if all(w in reglas.normalizar(p) for w in t.split())]
        else:
            vals = self.sugeridos + ["—"] + [p for p in self.todos if p not in self.sugeridos]
        self.lista.delete(0, "end")
        for p in vals:
            a = self.padre.arts.get(p)
            self.lista.insert("end", f"{p}   [{a['categoria']} · {a['unidad']}]" if a else p)
        self.valores = vals

    def _modo(self):
        nuevo = self.v_modo.get() == "nuevo"
        for w in self.w_nuevo:
            w.state(["!disabled"] if nuevo else ["disabled"])
        self.lista.config(state="disabled" if nuevo else "normal")

    def _ok(self):
        try:
            cant = facturas.num(self.v_cant.get())
            precio = facturas.num(self.v_precio.get())
            bonif = facturas.num(self.v_bonif.get() or "0")
        except ValueError:
            messagebox.showerror("Producto", "Cantidad, precio o descuento inválidos.", parent=self)
            return
        if not 0 <= bonif < 100:
            messagebox.showerror("Producto", "El descuento tiene que ser un % entre 0 y 99.", parent=self)
            return
        if cant <= 0:
            messagebox.showerror("Producto", "La cantidad tiene que ser mayor a cero.", parent=self)
            return
        if self.v_modo.get() == "existente":
            sel = self.lista.curselection()
            if not sel or self.valores[sel[0]] == "—":
                messagebox.showerror("Producto", "Elegí un producto de la lista.", parent=self)
                return
            a = self.padre.arts[self.valores[sel[0]]]
            self.resultado = {"producto": a["producto"], "categoria": a["categoria"], "unidad": a["unidad"] or "UNIDAD",
                              "nuevo": False, "conf": "elegido a mano", "cantidad": cant, "precio": precio, "bonif": bonif}
        else:
            nombre = self.v_nombre.get().strip().upper()
            if not nombre or self.v_cat.get() not in self.padre.app.maestros["productos"] or not self.v_uni.get().strip():
                messagebox.showerror("Producto", "Completá nombre, categoría (de la lista) y unidad.", parent=self)
                return
            if nombre in self.padre.arts:
                messagebox.showerror("Producto", "Ya existe un producto con ese nombre: elegilo de la lista.",
                                     parent=self)
                return
            self.resultado = {"producto": nombre, "categoria": self.v_cat.get(), "unidad": self.v_uni.get().strip().upper(),
                              "nuevo": True, "conf": "alta nueva", "cantidad": cant, "precio": precio, "bonif": bonif}
        self.destroy()
