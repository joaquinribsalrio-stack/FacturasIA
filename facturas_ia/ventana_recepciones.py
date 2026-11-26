"""Pantalla «Recepciones»: las OC del ERP con mercadería pendiente de recibir.

Se elige una OC, se ajusta lo que llegó (por defecto, todo lo pendiente), se adjunta el remito (opcional) y
se agrega a una lista. La lista queda guardada (recepciones_lista.json) y «Recepcionar todas» las carga en el
ERP una por una, con la verificación en la base. Si una quedó a medias, al reintentarla se recibe solo lo que
falta: nunca se recibe dos veces.
"""
import shutil
import time
import tkinter as tk
import uuid
from datetime import date, datetime
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import config, estilo
from .config import BASE, escribir_json, leer_json
from .util import CENTROS, parse_fecha, pesos
from .ventana import _tiempo_restante, tabla_flexible

ARCH_LISTA = BASE / "recepciones_lista.json"
CARPETA_REMITOS = BASE / "remitos"
ESTADOS_RECIBEN = ("Emitida", "Recibida")  # el ERP solo acepta entregas en estos estados


def _cant(x: float) -> str:
    return f"{x:g}".replace(".", ",")


def pendientes(oc: dict) -> list[float]:
    return [max(0.0, l["cantidad"] - l.get("recibida", 0)) for l in oc["lineas"]]


def remito_generico(usuario: str) -> Path:
    """El ERP exige un remito: si no hay, una hoja que dice que se recepcionó sin remito."""
    from PIL import Image, ImageDraw, ImageFont
    CARPETA_REMITOS.mkdir(exist_ok=True)
    destino = CARPETA_REMITOS / "sin_remito.png"
    img = Image.new("RGB", (1240, 900), "white")
    d = ImageDraw.Draw(img)
    try:
        grande, chica = ImageFont.truetype("segoeuib.ttf", 64), ImageFont.truetype("segoeui.ttf", 40)
    except OSError:
        grande = chica = ImageFont.load_default()
    d.text((80, 300), "RECEPCIÓN SIN REMITO", fill="black", font=grande)
    d.text((80, 420), f"Recepcionado con FacturasIA por {usuario or 'el operador'}.", fill="black", font=chica)
    d.text((80, 480), "El proveedor no entregó remito o no se adjuntó.", fill="black", font=chica)
    img.save(destino)
    return destino


class PanelRecepciones(ttk.Frame):
    def __init__(self, padre, app):
        super().__init__(padre)
        self.app = app
        self.lista: list[dict] = leer_json(ARCH_LISTA, [])
        self.a_recibir: dict[str, list[float]] = {}  # lo que se va a recibir de cada OC (mientras se arma)
        self.remito: dict[str, str] = {}
        self._prog = None
        self.v_buscar, self.v_centro = tk.StringVar(), tk.StringVar(value="Todos")
        self.v_fecha = tk.StringVar(value=date.today().strftime("%d/%m/%Y"))
        self.v_lote = tk.StringVar()
        self._armar_acciones()  # abajo primero: así nunca queda cortado
        self._armar_barra()
        divisor = self.divisor = tk.PanedWindow(self, orient="vertical", bg=estilo.FONDO, bd=0, sashwidth=10,
                                                sashrelief="flat", opaqueresize=True)
        divisor.pack(fill="both", expand=True, padx=16, pady=(4, 0))
        arriba = tk.PanedWindow(divisor, orient="horizontal", bg=estilo.FONDO, bd=0, sashwidth=10, sashrelief="flat",
                                opaqueresize=True)
        arriba.add(self._armar_ocs(arriba), minsize=320, stretch="always")
        arriba.add(self._armar_detalle(arriba), minsize=380, stretch="always")
        divisor.add(arriba, minsize=300, stretch="always")
        divisor.add(self._armar_lista(divisor), minsize=120, stretch="always")
        self.after(250, self._ubicar_divisor)
        self.v_buscar.trace_add("write", lambda *a: self.pintar_ocs())
        self.pintar_ocs()
        self._pintar_lista()

    # ---------- armado ----------
    def _ubicar_divisor(self):
        """Arriba (OC y lo que llegó) dos tercios del alto; la lista, el resto."""
        alto = self.divisor.winfo_height()
        if alto > 1:
            self.divisor.sash_place(0, 0, max(300, int(alto * 0.70)))
        else:
            self.after(250, self._ubicar_divisor)
    def _armar_barra(self):
        barra = ttk.Frame(self, padding=(16, 12, 16, 4))
        barra.pack(fill="x")
        ttk.Label(barra, text="Buscar").pack(side="left")
        e = ttk.Entry(barra, textvariable=self.v_buscar, width=28)
        e.pack(side="left", padx=(6, 16))
        estilo.ayuda(e, "Proveedor, número de OC o producto.")
        ttk.Label(barra, text="Centro").pack(side="left")
        cb = ttk.Combobox(barra, textvariable=self.v_centro, values=["Todos"] + CENTROS, width=8, state="readonly")
        cb.pack(side="left", padx=6)
        cb.bind("<<ComboboxSelected>>", lambda e: self.pintar_ocs())
        self.lbl_cuantas = ttk.Label(barra, style="Negrita.TLabel")
        self.lbl_cuantas.pack(side="right")

    def _armar_ocs(self, padre):
        marco = ttk.Frame(padre)
        ttk.Label(marco, text="OC con mercadería por recibir", font=estilo.LETRA_TITULO,
                  foreground=estilo.MARCA).pack(anchor="w", pady=(0, 4))
        self.tabla_ocs = tabla_flexible(marco, [
            ("oc", "OC", 1, 68, "w"), ("fecha", "Fecha", 1, 78, "w"), ("prov", "Proveedor", 2.2, 95, "w"),
            ("centro", "Centro", 0.7, 50, "w"), ("estado", "Estado", 1.2, 80, "w"), ("total", "Total", 1.1, 80, "e")], 8)
        self.tabla_ocs.marco.pack(fill="both", expand=True)
        self.tabla_ocs.tag_configure("enlista", background=estilo.FILA_LISTA)
        self.tabla_ocs.tag_configure("parcial", background=estilo.FILA_DUDOSO)
        self.tabla_ocs.bind("<<TreeviewSelect>>", lambda e: self._mostrar_oc())
        return marco

    def _armar_detalle(self, padre):
        det = ttk.LabelFrame(padre, text="Qué llegó", padding=(12, 8))
        self.lbl_oc = ttk.Label(det, style="Negrita.TLabel", text="Elegí una OC de la lista.")
        self.lbl_oc.pack(anchor="w")
        self.tabla_lin = tabla_flexible(det, [
            ("prod", "Producto", 3, 120, "w"), ("uni", "Unidad", 0.8, 55, "w"), ("ped", "Pedido", 0.8, 55, "e"),
            ("rec", "Recibido", 0.9, 65, "e"), ("pend", "Pendiente", 0.9, 78, "e"),
            ("ahora", "Recibe ahora", 1.1, 90, "e")], 8)
        self.tabla_lin.bind("<Double-1>", lambda e: self._editar_linea())
        self.tabla_lin.tag_configure("cambiado", background=estilo.FILA_DUDOSO)
        estilo.ayuda(self.tabla_lin, "Doble clic en un producto para cambiar lo que llegó (por ejemplo, si vino menos).")
        # Lo de abajo primero (side="bottom"): así la tabla se achica y estos controles siempre se ven
        datos = ttk.Frame(det)
        datos.pack(side="bottom", fill="x", pady=(8, 0))
        botones = ttk.Frame(det)
        botones.pack(side="bottom", fill="x")
        ttk.Button(botones, text="Todo lo pendiente", command=lambda: self._todo(True)).pack(side="left")
        ttk.Button(botones, text="Nada", command=lambda: self._todo(False)).pack(side="left", padx=6)
        ttk.Label(botones, text="Doble clic para cambiar una cantidad", style="Suave.TLabel").pack(side="left", padx=6)
        datos.columnconfigure(5, weight=1)
        ttk.Label(datos, text="Fecha").grid(row=0, column=0, sticky="w")
        estilo.campo_fecha(datos, self.v_fecha).grid(row=0, column=1, sticky="w", padx=(6, 14))
        ttk.Label(datos, text="Lote").grid(row=0, column=2, sticky="w")
        ttk.Entry(datos, textvariable=self.v_lote, width=12).grid(row=0, column=3, sticky="w", padx=(6, 14))
        estilo.ayuda(ttk.Button(datos, text="📎  Remito…", command=self._elegir_remito),
                     "Foto o PDF del remito. Sin remito se adjunta una hoja que dice que se recibió sin remito "
                     "(el ERP lo exige).").grid(row=0, column=4, sticky="w")
        self.lbl_remito = ttk.Label(datos, style="Suave.TLabel")
        self.lbl_remito.grid(row=0, column=5, sticky="w", padx=8)
        acciones = ttk.Frame(datos)  # renglón propio: entra aunque el panel sea angosto
        acciones.grid(row=1, column=0, columnspan=6, sticky="e", pady=(8, 0))
        self.b_agregar = ttk.Button(acciones, text="➕  Agregar a la lista", style="Principal.TButton",
                                    command=self._agregar)
        self.b_agregar.grid(row=0, column=1, sticky="e")
        self.b_otra = estilo.ayuda(
            ttk.Button(acciones, text="➕  Agregar y cargar otro remito", command=self._agregar_y_otra),
            "Agrega esta entrega a la lista y deja la misma OC lista para la siguiente entrega, con su propio remito.")
        self.b_otra.grid(row=0, column=0, sticky="e", padx=(0, 8))
        self.b_otra.grid_remove()
        self.tabla_lin.marco.pack(fill="both", expand=True, pady=(6, 4))
        return det

    def _armar_lista(self, padre):
        marco = ttk.Frame(padre)
        cab = ttk.Frame(marco)
        cab.pack(fill="x", pady=(6, 4))
        ttk.Label(cab, text="Lista para recepcionar", font=estilo.LETRA_TITULO, foreground=estilo.MARCA).pack(
            side="left")
        ttk.Label(cab, text="  queda guardada aunque cierres el programa", style="Suave.TLabel").pack(side="left")
        ttk.Button(cab, text="Quitar recepcionadas", command=self._quitar_hechas).pack(side="right")
        estilo.ayuda(ttk.Button(cab, text="📎  Reenviar remito", command=self._reenviar_remito),
                     "Para una recepción que quedó cargada pero sin el archivo del remito: lo vuelve a mandar "
                     "(no recibe nada de nuevo).").pack(side="right", padx=(0, 6))
        ttk.Button(cab, text="Quitar", command=self._quitar).pack(side="right", padx=6)
        self.tabla_lista = tabla_flexible(marco, [
            ("oc", "OC", 0.9, 80, "w"), ("prov", "Proveedor", 1.8, 120, "w"), ("que", "Qué se recibe", 1.6, 110, "w"),
            ("fecha", "Fecha", 0.9, 80, "w"), ("remito", "Remito", 1, 80, "w"), ("estado", "Estado", 2.4, 150, "w")], 4)
        self.tabla_lista.marco.pack(fill="both", expand=True)
        self.tabla_lista.configure(selectmode="extended")
        for tag, color in (("ok", estilo.FILA_OK), ("error", estilo.FILA_FALTA), ("cargando", estilo.FILA_DUDOSO),
                           ("aviso", estilo.FILA_INCOMPLETO)):
            self.tabla_lista.tag_configure(tag, background=color)
        return marco

    def _armar_acciones(self):
        abajo = tk.Frame(self, bg=estilo.SUPERFICIE, highlightthickness=1, highlightbackground=estilo.BORDE,
                         padx=16, pady=10)
        abajo.pack(fill="x", side="bottom", padx=16, pady=(8, 12))
        abajo.columnconfigure(0, weight=1)
        self.lbl_resumen = tk.Label(abajo, bg=estilo.SUPERFICIE, fg=estilo.TEXTO, font=estilo.LETRA_NEGRITA, anchor="w")
        self.lbl_resumen.grid(row=0, column=0, sticky="we")
        self.b_recepcionar = estilo.ayuda(
            ttk.Button(abajo, text="▶  Recepcionar todas", style="Cargar.TButton", command=self._recepcionar),
            "Carga en el ERP todas las recepciones de la lista que falten (antes te muestra un resumen).")
        self.b_recepcionar.grid(row=0, column=1, sticky="e")
        self.fr_progreso = tk.Frame(abajo, bg=estilo.SUPERFICIE)
        self.fr_progreso.columnconfigure(0, weight=1)
        self.barra = ttk.Progressbar(self.fr_progreso, mode="determinate", maximum=1)
        self.barra.grid(row=0, column=0, sticky="we")
        self.lbl_falta = tk.Label(self.fr_progreso, bg=estilo.SUPERFICIE, fg=estilo.MARCA_OSCURA,
                                  font=estilo.LETRA_NEGRITA)
        self.lbl_falta.grid(row=0, column=1, sticky="e", padx=(12, 0))
        self.lbl_progreso = tk.Label(self.fr_progreso, bg=estilo.SUPERFICIE, fg=estilo.TEXTO_SUAVE, anchor="w")
        self.lbl_progreso.grid(row=1, column=0, columnspan=2, sticky="we", pady=(4, 0))

    # ---------- OC pendientes ----------
    def ocs_pendientes(self) -> list[dict]:
        return [o for o in self.app.ocs if o["estado"] in ESTADOS_RECIBEN and o["lineas"] and any(pendientes(o))]

    def pintar_ocs(self):
        sel = self.tabla_ocs.selection()
        self.tabla_ocs.delete(*self.tabla_ocs.get_children())
        texto, centro = self.v_buscar.get().strip().lower(), self.v_centro.get()
        en_lista = {it["oc_id"] for it in self.lista if not it.get("ok")}
        ocs = sorted(self.ocs_pendientes(), key=lambda o: o["fechaEmision"], reverse=True)
        vistas = 0
        for o in ocs:
            if centro != "Todos" and o["centro"] != centro:
                continue
            if texto and texto not in " ".join([o["numero"], o["proveedor"]] + [l["producto"] for l in o["lineas"]]).lower():
                continue
            parcial = any(l.get("recibida") for l in o["lineas"])
            fecha = o["fechaEmision"][:10]
            self.tabla_ocs.insert("", "end", iid=o["id"], tags=("enlista",) if o["id"] in en_lista else
                                  (("parcial",) if parcial else ()), values=(
                o["numero"], f"{fecha[8:10]}/{fecha[5:7]}/{fecha[:4]}" if len(fecha) == 10 else fecha, o["proveedor"],
                o["centro"], ("En la lista" if o["id"] in en_lista else "Parcial" if parcial else "Sin recepción"),
                pesos(o["total"])))
            vistas += 1
        self.tabla_ocs.selection_set([i for i in sel if self.tabla_ocs.exists(i)])
        self.lbl_cuantas.config(text=f"{vistas} OC por recibir" + (f" (de {len(ocs)})" if vistas != len(ocs) else ""))

    def _oc(self, oc_id):
        return next((o for o in self.app.ocs if o["id"] == oc_id), None)

    def _actual(self):
        sel = self.tabla_ocs.selection()
        return self._oc(sel[0]) if sel else None

    # ---------- entregas de una OC ----------
    def _en_lista(self, oc_id: str) -> list[dict]:
        """Entregas de esa OC que están en la lista y todavía no se cargaron (en orden)."""
        return [it for it in self.lista if it["oc_id"] == oc_id and not it.get("ok")]

    def _base(self, oc: dict) -> list[float]:
        """Lo que va a quedar recibido de cada línea con las entregas que ya están en la lista."""
        base = [l.get("recibida", 0) for l in oc["lineas"]]
        for it in self._en_lista(oc["id"]):
            base = [max(b, o) for b, o in zip(base, it["objetivo"])]
        return base

    def _pend(self, oc: dict) -> list[float]:
        return [max(0.0, l["cantidad"] - b) for l, b in zip(oc["lineas"], self._base(oc))]

    def _rehacer_objetivos(self, oc_id: str):
        """Si se quitó una entrega, las que siguen de esa OC se recalculan con lo suyo (no se suman dos veces)."""
        oc = self._oc(oc_id)
        if not oc:
            return
        base = [l.get("recibida", 0) for l in oc["lineas"]]
        for it in self._en_lista(oc_id):
            entrega = it.get("entrega") or [max(0.0, o - b) for o, b in zip(it["objetivo"], base)]
            it["objetivo"] = [round(b + e, 4) for b, e in zip(base, entrega)]
            base = it["objetivo"]

    def _mostrar_oc(self):
        oc = self._actual()
        self.tabla_lin.delete(*self.tabla_lin.get_children())
        if not oc:
            self.lbl_oc.config(text="Elegí una OC de la lista.")
            self.lbl_remito.config(text="")
            self.b_otra.grid_remove()
            return
        pend = self._pend(oc)
        ahora = self.a_recibir.setdefault(oc["id"], list(pend))
        ya = len(self._en_lista(oc["id"]))
        self.lbl_oc.config(text=f"{oc['numero']} · {oc['proveedor']} · {oc['centro']}"
                                + (f"   ·   {ya} entrega(s) ya en la lista: esta es la entrega {ya + 1}" if ya else ""))
        for i, (l, p, a) in enumerate(zip(oc["lineas"], pend, ahora)):
            self.tabla_lin.insert("", "end", iid=str(i), tags=("cambiado",) if abs(a - p) > 0.0001 else (), values=(
                l["producto"], l.get("unidad", ""), _cant(l["cantidad"]), _cant(l.get("recibida", 0)), _cant(p),
                _cant(a)))
        r = self.remito.get(oc["id"])
        self.lbl_remito.config(text=("📎 " + Path(r).name) if r else "sin remito")
        # Si la cantidad no es la pendiente, hay (o puede haber) otra entrega: botón para cargar el siguiente remito
        if any(abs(a - p) > 0.0001 for a, p in zip(ahora, pend)):
            self.b_otra.grid()
        else:
            self.b_otra.grid_remove()

    def _editar_linea(self):
        oc, sel = self._actual(), self.tabla_lin.selection()
        if not oc or not sel:
            return
        i = int(sel[0])
        p = self._pend(oc)[i]
        v = simpledialog.askfloat("Recibe ahora", f"{oc['lineas'][i]['producto']}\n\nPendiente: {_cant(p)}. "
                                                  "¿Cuánto llegó en esta entrega?", parent=self, minvalue=0,
                                  initialvalue=self.a_recibir[oc["id"]][i])
        if v is None:
            return
        if v > p + 0.0001 and not messagebox.askyesno(
                "Recibe ahora", f"Llegó {_cant(v)} y quedaba pendiente {_cant(p)}: se va a recibir MÁS de lo pedido. "
                                "¿Es correcto?", parent=self):
            return
        cambio = abs(v - self.a_recibir[oc["id"]][i]) > 0.0001
        self.a_recibir[oc["id"]][i] = round(v, 4)
        self._mostrar_oc()
        # Cambió lo que llegó: cada entrega lleva su remito, se pide en el momento
        if cambio and not self.remito.get(oc["id"]):
            self._elegir_remito(f"Remito de esta entrega de {oc['numero']} (Cancelar = sin remito)")

    def _todo(self, todo: bool):
        oc = self._actual()
        if oc:
            self.a_recibir[oc["id"]] = self._pend(oc) if todo else [0.0] * len(oc["lineas"])
            self._mostrar_oc()

    def _elegir_remito(self, titulo: str = ""):
        oc = self._actual()
        if not oc:
            messagebox.showinfo("Recepciones", "Elegí primero la OC.", parent=self)
            return
        ruta = filedialog.askopenfilename(parent=self, title=titulo or f"Remito de {oc['numero']}",
                                          filetypes=[("Remito (foto o PDF)", "*.jpg *.jpeg *.png *.pdf")])
        if ruta:
            if Path(ruta).stat().st_size > 12 * 1024 * 1024:
                messagebox.showerror("Recepciones", "El ERP no acepta archivos de más de 12 MB.", parent=self)
                return
            self.remito[oc["id"]] = ruta
            self._mostrar_oc()

    def _agregar_y_otra(self):
        """Agrega esta entrega y deja la misma OC lista para la siguiente (con su propio remito)."""
        oc = self._actual()
        if not oc or not self._agregar():
            return
        self.tabla_ocs.selection_set(oc["id"])
        self.tabla_ocs.see(oc["id"])
        self._mostrar_oc()
        if not any(self._pend(oc)):
            messagebox.showinfo("Recepciones", f"Con lo que está en la lista ya no queda nada pendiente de la "
                                               f"{oc['numero']}. Si llegó más, cambiá la cantidad con doble clic.",
                                parent=self)
            return
        self._elegir_remito(f"Remito de la siguiente entrega de {oc['numero']} (Cancelar = sin remito)")

    def _agregar(self) -> bool:
        oc = self._actual()
        if not oc:
            messagebox.showinfo("Recepciones", "Elegí una OC de la lista.", parent=self)
            return False
        pend = self._pend(oc)
        ahora = self.a_recibir.get(oc["id"]) or pend
        if not any(ahora):
            messagebox.showinfo("Recepciones", "No hay nada para recibir: poné al menos una cantidad.", parent=self)
            return False
        try:
            fecha = parse_fecha(self.v_fecha.get())
        except ValueError:
            messagebox.showerror("Recepciones", "La fecha tiene que ser dd/mm/aaaa.", parent=self)
            return False
        id_ = uuid.uuid4().hex[:10]
        archivo = self.remito.get(oc["id"])
        if archivo:  # se guarda una copia: el original puede moverse o borrarse antes de recepcionar
            CARPETA_REMITOS.mkdir(exist_ok=True)
            copia = CARPETA_REMITOS / f"{id_}{Path(archivo).suffix.lower()}"
            shutil.copy2(archivo, copia)
            archivo = str(copia)
        n = len(self._en_lista(oc["id"])) + 1
        if all(abs(a - p) < 0.0001 for a, p in zip(ahora, pend)):
            que = "todo lo pendiente"
        elif any(a > p + 0.0001 for a, p in zip(ahora, pend)):
            que = "más de lo pedido"
        else:
            que = f"parcial ({sum(1 for a, p in zip(ahora, pend) if a < p - 0.0001)} producto(s) con menos)"
        if n > 1:
            que = f"entrega {n}: {que}"
        item = {"id": id_, "oc_id": oc["id"], "numero": oc["numero"], "proveedor": oc["proveedor"],
                "centro": oc["centro"], "fecha": fecha.isoformat(), "lote": self.v_lote.get().strip(),
                "entrega": [round(a, 4) for a in ahora],
                "objetivo": [round(b + a, 4) for b, a in zip(self._base(oc), ahora)],
                "que": que, "archivo": archivo or "", "con_remito": bool(archivo), "estado": "", "ok": False}
        self.lista.append(item)
        self._guardar()
        self.a_recibir.pop(oc["id"], None)
        self.remito.pop(oc["id"], None)
        self.v_lote.set("")
        self._pintar_lista()
        self.pintar_ocs()
        return True

    # ---------- lista ----------
    def _guardar(self):
        escribir_json(ARCH_LISTA, self.lista)

    def _pintar_lista(self):
        self.tabla_lista.delete(*self.tabla_lista.get_children())
        for it in self.lista:
            tag = "aviso" if it.get("estado", "").startswith("⚠") else "ok" if it.get("ok") else \
                "error" if it.get("estado", "").startswith("❌") else \
                "cargando" if it.get("estado", "").startswith("⏳") else ""
            f = it["fecha"]
            self.tabla_lista.insert("", "end", iid=it["id"], tags=(tag,) if tag else (), values=(
                it["numero"], it["proveedor"], it["que"], f"{f[8:10]}/{f[5:7]}/{f[:4]}",
                "adjunto" if it["con_remito"] else "sin remito", it.get("estado") or "Lista para recepcionar"))
        faltan = [it for it in self.lista if not it.get("ok")]
        self.lbl_resumen.config(text=f"{len(faltan)} recepción(es) para cargar" if faltan
                                else "La lista está vacía: agregá recepciones desde arriba.")

    def _quitar(self):
        sel = set(self.tabla_lista.selection())
        if self.app.ocupado and any(not it.get("ok") for it in self.lista if it["id"] in sel):
            messagebox.showinfo("Recepciones", "Esperá a que termine la carga.", parent=self)
            return
        ocs = {it["oc_id"] for it in self.lista if it["id"] in sel}
        self.lista = [it for it in self.lista if it["id"] not in sel]
        for oc_id in ocs:  # las entregas que siguen de esa OC se recalculan
            self._rehacer_objetivos(oc_id)
        self._guardar()
        self._pintar_lista()
        self.pintar_ocs()

    def _quitar_hechas(self):
        self.lista = [it for it in self.lista if not it.get("ok")]
        self._guardar()
        self._pintar_lista()

    def _reenviar_remito(self):
        if self.app.ocupado:
            messagebox.showinfo("Recepciones", "Esperá a que termine la carga.", parent=self)
            return
        sel = [it for it in self.lista if it["id"] in self.tabla_lista.selection()]
        elegidas = [it for it in sel if it.get("ok") and it.get("con_remito")]
        if not elegidas:
            messagebox.showinfo("Recepciones", "Elegí en la lista una recepción ya cargada que tenga remito adjunto.",
                                parent=self)
            return
        faltan = [it for it in elegidas if not Path(it["archivo"]).exists()]
        if faltan:
            messagebox.showerror("Recepciones", "No está la copia del remito de: "
                                 + ", ".join(it["numero"] for it in faltan), parent=self)
            return
        self.app.ocupar(True)
        self.app.trabajo = "recepciones"
        self.app.trabajador.pedidos.put(("reenviar_remitos", ([dict(it) for it in elegidas], self.app.demo)))

    def _recepcionar(self):
        if self.app.ocupado:
            messagebox.showinfo("Recepciones", "Hay otra carga en curso, esperá a que termine.", parent=self)
            return
        faltan = [it for it in self.lista if not it.get("ok")]
        if not faltan:
            messagebox.showinfo("Recepciones", "No hay recepciones para cargar.", parent=self)
            return
        if not messagebox.askyesno("Confirmar recepciones", f"Se van a recepcionar {len(faltan)} OC en el ERP:\n\n"
                                   + "\n".join(f"• {it['numero']} · {it['proveedor']} · {it['que']}"
                                               + ("" if it["con_remito"] else " · sin remito") for it in faltan[:15])
                                   + ("\n…" if len(faltan) > 15 else "") + "\n\n¿Recepcionar?", parent=self):
            return
        generico = None
        for it in faltan:
            if not it["archivo"]:
                generico = generico or remito_generico(self.app.cfg.get("usuario_erp", ""))
            it["estado"] = "⏳ en espera…"
        self._pintar_lista()
        self._guardar()
        tareas = [dict(it, archivo=it["archivo"] or str(generico)) for it in faltan]
        self.app.ocupar(True)
        self.app.trabajo = "recepciones"
        self.b_recepcionar.state(["disabled"])
        self.app.trabajador.pedidos.put(("recepciones", (tareas, self.app.demo)))

    def actualizar_item(self, id_: str, texto: str, remito_id: str = ""):
        it = next((x for x in self.lista if x["id"] == id_), None)
        if it:
            # «⚠ Recepcionada…»: lo recibido ya está (no se vuelve a recibir); falta guardar el remito
            it["estado"] = texto
            it["ok"] = texto.startswith("✅") or texto.startswith("⚠") or (it.get("ok") and texto.startswith("⏳"))
            if remito_id:
                it["remito_id"] = remito_id
            self._guardar()
            self._pintar_lista()

    # ---------- progreso ----------
    def progreso(self, hechos: int, total: int, texto: str):
        ahora = time.time()
        if self._prog is None:
            self._prog = [ahora, 0, 1, ""]
            self.fr_progreso.grid(row=1, column=0, columnspan=2, sticky="we", pady=(10, 0))
        p = self._prog
        p[1], p[2], p[3] = hechos, max(total, 1), texto or p[3]
        self.barra.config(maximum=p[2], value=hechos)
        seg = (ahora - p[0]) / hechos if hechos else 40
        self.lbl_falta.config(text=f"{int(hechos / p[2] * 100)} % · " + _tiempo_restante(seg * (p[2] - hechos)))
        self.lbl_progreso.config(text=f"Paso {min(hechos + 1, p[2])} de {p[2]}" + (f" · {p[3]}" if p[3] else ""))

    def terminado(self):
        self._prog = None
        self.fr_progreso.grid_forget()
        self.b_recepcionar.state(["!disabled"])
        for it in self.lista:
            if it.get("estado", "").startswith("⏳"):
                it["estado"] = ""
        self._guardar()
        self._pintar_lista()
        self.pintar_ocs()
