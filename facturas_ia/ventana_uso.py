"""Ventana «Uso de la IA»: facturas leídas, solicitudes a OpenAI y facturas cargadas, por día y por PC."""
import threading
import tkinter as tk
from datetime import date
from tkinter import ttk

from . import contador, estilo, github
from .ventana import tabla_flexible

COSTO_SOLICITUD = 0.006  # US$ aproximados por solicitud con gpt-6.1-terra (lo real depende del tamaño de cada factura)


class DialogoUso(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.title("Uso de la IA")
        self.transient(app)
        self.configure(bg=estilo.FONDO)
        app.update_idletasks()
        w, h = max(620, min(860, app.winfo_width() - 40)), max(380, min(560, app.winfo_height() - 40))
        self.geometry(f"{w}x{h}+{app.winfo_rootx() + (app.winfo_width() - w) // 2}+{app.winfo_rooty() + 40}")
        self.minsize(620, 380)
        estilo.encabezado(self, "Uso de la IA", "facturas leídas, solicitudes a OpenAI y cargas, de todas las PCs")
        abajo = ttk.Frame(self, padding=(16, 8, 16, 14))
        abajo.pack(fill="x", side="bottom")
        self.lbl_estado = ttk.Label(abajo, style="Suave.TLabel", wraplength=560, justify="left")
        self.lbl_estado.pack(side="left", fill="x", expand=True)
        ttk.Button(abajo, text="Cerrar", command=self.destroy).pack(side="right")
        self.b_act = ttk.Button(abajo, text="🔄  Actualizar", command=self._traer)
        self.b_act.pack(side="right", padx=8)
        self.lbl_totales = ttk.Label(self, style="Negrita.TLabel", padding=(16, 12, 16, 4), wraplength=800,
                                     justify="left")
        self.lbl_totales.pack(fill="x")
        marco = ttk.Frame(self, padding=(16, 4))
        marco.pack(fill="both", expand=True)
        self.tabla = tabla_flexible(marco, [
            ("fecha", "Fecha", 1, 90, "w"), ("pc", "PC / usuario", 2.2, 160, "w"),
            ("lecturas", "Facturas leídas", 1.1, 100, "e"), ("solicitudes", "Solicitudes IA", 1.1, 100, "e"),
            ("costo", "≈ US$", 0.8, 70, "e"), ("cargadas", "Cargadas", 0.9, 80, "e")], 12)
        self.tabla.marco.pack(fill="both", expand=True)
        self.tabla.tag_configure("total", background=estilo.MARCA_CLARA)
        self.grab_set()
        self._traer()

    def _traer(self):
        res = {}

        def correr():
            try:
                try:
                    contador.sincronizar()  # primero lo de esta PC, así el total está al día
                except github.ErrorGitHub:
                    pass
                res["ok"] = contador.todos()
            except Exception as e:
                res["error"] = e

        self.b_act.state(["disabled"])
        self.lbl_estado.config(text="Trayendo los contadores de GitHub…", foreground=estilo.TEXTO_SUAVE)
        hilo = threading.Thread(target=correr, daemon=True)
        hilo.start()

        def esperar():
            if hilo.is_alive():
                self.after(200, esperar)
                return
            if not self.winfo_exists():
                return
            self.b_act.state(["!disabled"])
            if "error" in res:
                self.lbl_estado.config(text=f"✖ {res['error']}", foreground=estilo.ROJO)
                return
            self._mostrar(res["ok"])

        esperar()

    def _mostrar(self, pcs: list[dict]):
        self.tabla.delete(*self.tabla.get_children())
        filas, mes = [], date.today().strftime("%Y-%m")
        tot_mes = {c: 0 for c in contador.CAMPOS}
        for d in pcs:
            nombre = (d.get("usuario") or d["pc"]) + (" (esta PC)" if d.get("esta_pc") else "")
            for dia, v in d.get("dias", {}).items():
                filas.append((dia, nombre, v))
                if dia.startswith(mes):
                    for c in contador.CAMPOS:
                        tot_mes[c] += v.get(c, 0)
        filas.sort(key=lambda x: (x[0], x[1]), reverse=True)
        for dia, nombre, v in filas:
            fecha = f"{dia[8:10]}/{dia[5:7]}/{dia[:4]}"
            self.tabla.insert("", "end", values=(fecha, nombre, v.get("lecturas", 0), v.get("solicitudes", 0),
                                                 f"{v.get('solicitudes', 0) * COSTO_SOLICITUD:.2f}".replace(".", ","),
                                                 v.get("cargadas", 0)))
        costo = f"{tot_mes['solicitudes'] * COSTO_SOLICITUD:.2f}".replace(".", ",")
        self.lbl_totales.config(text=f"Este mes, entre todas las PCs: {tot_mes['lecturas']} facturas leídas · "
                                     f"{tot_mes['solicitudes']} solicitudes a OpenAI (≈ US$ {costo}) · "
                                     f"{tot_mes['cargadas']} cargadas en el ERP")
        sin_github = "" if github.disponible() else " Esta copia no tiene acceso a GitHub: se ve solo esta PC."
        self.lbl_estado.config(text=f"{len(pcs)} PC(s). El costo es aproximado (≈ US$ {str(COSTO_SOLICITUD).replace(".", ",")} por "
                                    f"solicitud): el real está en platform.openai.com › Usage.{sin_github}",
                               foreground=estilo.TEXTO_SUAVE)
