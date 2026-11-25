"""Ventana «Desde Drive»: las facturas de las carpetas «Por cargar» y «Cargadas» de Google Drive.

Se eligen una o varias y pasan a la lista de facturas (se bajan a drive_descargas/ y las lee la IA).
Todo lo que va a internet corre en un hilo aparte: la ventana no se traba.
"""
import threading
import tkinter as tk
from datetime import datetime
from tkinter import messagebox, ttk

from . import drive, estilo
from .config import CARPETA_DRIVE
from .ventana import tabla_flexible


def _fecha(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone().strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return ""


def _tamano(n) -> str:
    n = int(n or 0)
    return f"{n / 1048576:.1f} MB".replace(".", ",") if n >= 1048576 else f"{max(1, n // 1024)} KB"


class DialogoDrive(tk.Toplevel):
    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.cfg = panel.app.cfg
        self.subs = self.cfg.get("drive_subcarpetas") or {}
        self.archivos = {drive.POR_CARGAR: [], drive.CARGADAS: []}
        self.title("Facturas en Google Drive")
        self.transient(panel.winfo_toplevel())
        self.configure(bg=estilo.FONDO)
        p = panel.winfo_toplevel()
        w, h = min(900, p.winfo_width() - 40), min(600, p.winfo_height() - 40)
        self.geometry(f"{w}x{h}+{p.winfo_rootx() + (p.winfo_width() - w) // 2}+{p.winfo_rooty() + 30}")
        self.minsize(640, 400)
        estilo.encabezado(self, "Google Drive", f"Carpeta «{self.cfg.get('drive_carpeta_nombre')}»")

        abajo = ttk.Frame(self, padding=(16, 10, 16, 14))
        abajo.pack(fill="x", side="bottom")
        self.lbl_estado = ttk.Label(abajo, style="Suave.TLabel")
        self.lbl_estado.pack(side="left", fill="x", expand=True)
        ttk.Button(abajo, text="Cerrar", command=self.destroy).pack(side="right")
        self.b_hojas = estilo.ayuda(
            ttk.Button(abajo, text="📑  Como una factura de varias hojas", command=lambda: self._agregar(True)),
            "Las elegidas son las hojas de UNA sola factura.")
        self.b_hojas.pack(side="right", padx=8)
        self.b_agregar = ttk.Button(abajo, text="➕  Agregar a la lista", style="Principal.TButton",
                                    command=lambda: self._agregar(False))
        self.b_agregar.pack(side="right")

        arriba = ttk.Frame(self, padding=(16, 10, 16, 0))
        arriba.pack(fill="x")
        ttk.Label(arriba, text="Elegí una o varias (Ctrl o Shift + clic) y apretá «Agregar a la lista».",
                  style="Suave.TLabel").pack(side="left")
        self.b_actualizar = ttk.Button(arriba, text="🔄  Actualizar", command=self._listar)
        self.b_actualizar.pack(side="right")

        self.pestanas = ttk.Notebook(self)
        self.pestanas.pack(fill="both", expand=True, padx=16, pady=8)
        self.tablas = {}
        for nombre in (drive.POR_CARGAR, drive.CARGADAS):
            marco = ttk.Frame(self.pestanas, padding=6)
            t = tabla_flexible(marco, [("nombre", "Archivo", 4, 200, "w"), ("fecha", "Modificado", 1.4, 120, "w"),
                                       ("tam", "Tamaño", 0.8, 70, "e"), ("lista", "", 1.2, 90, "w")], 12)
            t.configure(selectmode="extended")
            t.marco.pack(fill="both", expand=True)
            t.bind("<Double-1>", lambda e: self._agregar(False))
            self.tablas[nombre] = t
            self.pestanas.add(marco, text=f"  {nombre}  ")
        self.grab_set()
        self._listar()

    def _en_hilo(self, trabajo, al_terminar, texto):
        res = {}

        def correr():
            try:
                res["ok"] = trabajo()
            except Exception as e:
                res["error"] = e

        self.lbl_estado.config(text=texto, foreground=estilo.TEXTO_SUAVE)
        for b in (self.b_agregar, self.b_hojas, self.b_actualizar):
            b.state(["disabled"])
        hilo = threading.Thread(target=correr, daemon=True)
        hilo.start()

        def esperar():
            if hilo.is_alive():
                self.after(200, esperar)
            elif self.winfo_exists():
                for b in (self.b_agregar, self.b_hojas, self.b_actualizar):
                    b.state(["!disabled"])
                al_terminar(res.get("ok"), res.get("error"))

        esperar()

    def _listar(self):
        d = self.panel.drive()

        def trabajo():
            return {n: d.archivos(self.subs[n]) for n in (drive.POR_CARGAR, drive.CARGADAS)}

        def listo(res, error):
            if error:
                self.lbl_estado.config(text=f"✖ {error}", foreground=estilo.ROJO)
                return
            self.archivos = res
            en_lista = self.panel.ids_drive_en_lista()
            for nombre, t in self.tablas.items():
                t.delete(*t.get_children())
                for a in res[nombre]:
                    t.insert("", "end", iid=a["id"], values=(a["name"], _fecha(a.get("modifiedTime", "")),
                                                             _tamano(a.get("size")),
                                                             "en la lista" if a["id"] in en_lista else ""))
                self.pestanas.tab(list(self.tablas).index(nombre), text=f"  {nombre} ({len(res[nombre])})  ")
            self.lbl_estado.config(text=f"{len(res[drive.POR_CARGAR])} por cargar · "
                                        f"{len(res[drive.CARGADAS])} cargadas")

        self._en_hilo(trabajo, listo, "Leyendo las carpetas de Drive…")

    def _agregar(self, varias_hojas: bool):
        nombre = list(self.tablas)[self.pestanas.index("current")]
        t = self.tablas[nombre]
        ids = list(t.selection())
        if not ids:
            messagebox.showinfo("Google Drive", "Elegí una o varias facturas de la lista.", parent=self)
            return
        if varias_hojas and len(ids) < 2:
            messagebox.showinfo("Google Drive", "Para una factura de varias hojas elegí todas sus hojas.", parent=self)
            return
        elegidos = [a for a in self.archivos[nombre] if a["id"] in ids]
        d = self.panel.drive()

        def trabajo():
            return [(d.descargar(a, CARPETA_DRIVE), a) for a in elegidos]

        def listo(res, error):
            if error:
                self.lbl_estado.config(text=f"✖ {error}", foreground=estilo.ROJO)
                return
            origen = self.subs[nombre]
            for ruta, a in res:
                self.panel.origen_drive[str(ruta)] = (a["id"], origen, a["name"])
            if varias_hojas:
                grupos = [sorted((r for r, _ in res), key=lambda r: r.name.lower())]
            else:
                grupos = [[r] for r, _ in res]
            self.panel.leer_desde_drive(grupos)
            self.destroy()

        self._en_hilo(trabajo, listo, f"Bajando {len(elegidos)} archivo(s) de Drive…")
