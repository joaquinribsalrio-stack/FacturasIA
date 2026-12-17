"""Facturas IA: lee facturas de proveedores con IA (OpenAI) y las carga en el ERP.

Al abrir se ve la pantalla de inicio con un solo botón, «Iniciar». La primera vez pide los datos
(usuario y clave del ERP y clave de OpenAI); después entra directo al ERP real.
Todo lo que toca el ERP corre en un hilo aparte (trabajador.py), dueño del navegador.
"""
import os
import queue
import threading
import tkinter as tk
import tkinter.font
from datetime import datetime
from tkinter import filedialog, messagebox, ttk

from . import VERSION, config, contador, drive, estilo, ia
from .estado import Registro, NCPendientes
from .trabajador import Trabajador

DEMO = os.environ.get("FACTURAS_IA_DEMO") == "1"  # solo para pruebas internas: no se ofrece en la ventana


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Facturas IA · Proveedores → ERP")
        self.cfg = config.cargar_config()
        self.demo = DEMO
        self.registro = Registro(demo=self.demo)
        self.pendientes = NCPendientes(demo=self.demo)
        self.ocs, self.maestros = [], None
        self.ocupado = False
        self.panel = None
        self.panel_rec = None  # pantalla «Recepciones»
        self.panel_arca = None  # pantalla «Cruce con ARCA»
        self.pestanas = None
        self.trabajo = "facturas"  # qué pantalla tiene la carga en curso (para la barra de progreso)
        self.eventos = queue.Queue()
        self.trabajador = Trabajador(self)
        self.trabajador.start()
        estilo.aplicar(self)
        self._ajustar_a_pantalla()
        self._armar()
        self.protocol("WM_DELETE_WINDOW", self._salir)
        self.after(150, self._procesar_eventos)
        contador.definir_usuario(self.cfg.get("usuario_erp"))
        self.after(8000, self._sincronizar_contador)

    # ---------- armado ----------
    def _ajustar_a_pantalla(self):
        """Tamaño según la pantalla (85 %), centrada, con un mínimo en el que todo se ve."""
        # Filas de las tablas según la letra (con la escala de Windows al 125 % o 150 % no se cortan)
        alto = tk.font.Font(font=estilo.LETRA).metrics("linespace")
        ttk.Style(self).configure("Treeview", rowheight=int(alto * 1.75))
        an, al = self.winfo_screenwidth(), self.winfo_screenheight()
        w, h = max(1000, int(an * 0.85)), max(660, int(al * 0.85))
        w, h = min(w, an), min(h, al - 40)
        self.geometry(f"{w}x{h}+{(an - w) // 2}+{max(0, (al - h) // 2 - 20)}")
        self.minsize(min(1000, an), min(640, al - 40))

    def _armar(self):
        cab = estilo.encabezado(self, "Facturas IA", "Facturas de proveedores → ERP, leídas con inteligencia artificial")
        ttk.Button(cab, text="⚙  Configuración", style="Encabezado.TButton", command=self.configuracion).pack(
            side="right")
        estilo.ayuda(ttk.Button(cab, text="📊  Uso de la IA", style="Encabezado.TButton", command=self.uso),
                     "Facturas leídas, solicitudes a OpenAI y facturas cargadas, por día, de todas las PCs.").pack(
            side="right", padx=(0, 8))
        self.lbl_usuario = tk.Label(cab, bg=estilo.MARCA_OSCURA, fg="#d7c4b8", font=estilo.LETRA)
        self.lbl_usuario.pack(side="right", padx=12)
        self.b_actualizar = estilo.ayuda(
            ttk.Button(cab, text="🔄  Actualizar datos del ERP", style="Encabezado.TButton", command=self.conectar),
            "Vuelve a traer del ERP los proveedores, productos y órdenes de compra.")

        # Barra de abajo: última novedad y el registro completo (desplegable)
        barra = ttk.Frame(self, padding=(16, 2, 16, 6))
        barra.pack(fill="x", side="bottom")
        self.lbl_ultimo = ttk.Label(barra, style="Suave.TLabel")
        self.lbl_ultimo.pack(side="left", fill="x", expand=True)
        self.b_registro = ttk.Button(barra, text="Ver registro ▴", style="Enlace.TButton", command=self._ver_registro)
        self.b_registro.pack(side="right")
        self.txt_log = estilo.texto_log(self, alto=7)

        self.fr_principal = ttk.Frame(self)
        self.fr_principal.pack(fill="both", expand=True)
        self._pantalla_inicio()

    def _pantalla_inicio(self, error: str = ""):
        """Pantalla de bienvenida: un solo botón para empezar."""
        for w in self.fr_principal.winfo_children():
            w.destroy()
        self.panel = self.panel_rec = self.panel_arca = self.pestanas = None
        self.b_actualizar.pack_forget()
        self._mostrar_usuario()
        caja = tk.Frame(self.fr_principal, bg=estilo.SUPERFICIE, highlightthickness=1,
                        highlightbackground=estilo.BORDE, padx=48, pady=36)
        caja.place(relx=0.5, rely=0.45, anchor="center")
        tk.Label(caja, text="🧾", bg=estilo.SUPERFICIE, font=("Segoe UI Emoji", 40)).pack()
        tk.Label(caja, text="Carga de facturas de proveedores", bg=estilo.SUPERFICIE, fg=estilo.MARCA_OSCURA,
                 font=("Segoe UI Semibold", 18)).pack(pady=(6, 4))
        tk.Label(caja, text="Agregás las facturas (PDF o fotos), la IA las lee y vos revisás antes de cargarlas "
                            "en el ERP.", bg=estilo.SUPERFICIE, fg=estilo.TEXTO_SUAVE, font=("Segoe UI", 11),
                 wraplength=440, justify="center").pack(pady=(0, 20))
        self.b_iniciar = tk.Button(caja, text="Iniciar", command=self.iniciar, bg=estilo.VERDE, fg="white",
                                   activebackground=estilo.VERDE_OSCURO, activeforeground="white",
                                   font=("Segoe UI Semibold", 15), relief="flat", bd=0, padx=56, pady=10,
                                   cursor="hand2")
        self.b_iniciar.pack()
        self.lbl_inicio = tk.Label(caja, text=error, bg=estilo.SUPERFICIE, fg=estilo.ROJO if error else
                                   estilo.TEXTO_SUAVE, font=estilo.LETRA, wraplength=440, justify="center")
        self.lbl_inicio.pack(pady=(14, 0))
        if not config.configurada(self.cfg) and not error:
            self.lbl_inicio.config(text="La primera vez te va a pedir tu usuario del ERP y la clave de OpenAI.")
        self.bind("<Return>", lambda e: self.iniciar() if self.panel is None else None)

    def _mostrar_usuario(self):
        u = self.cfg.get("usuario_erp")
        self.lbl_usuario.config(text=(f"👤 {u}" if u else "") + ("   ·   PRUEBA" if self.demo else ""))

    def iniciar(self):
        if self.ocupado:
            return
        if not self.demo and not config.configurada(self.cfg):
            d = DialogoConfig(self, primera_vez=True)
            self.wait_window(d)
            if not config.configurada(self.cfg):
                return
        self.b_iniciar.config(state="disabled", text="Conectando…", bg=estilo.SELECCION)
        self.lbl_inicio.config(text="Ingresando al ERP y trayendo proveedores y productos… (puede tardar un minuto)",
                               fg=estilo.TEXTO_SUAVE)
        self.conectar()

    def conectar(self):
        if self.ocupado:
            return
        self.ocupar(True)
        self.trabajador.pedidos.put(("conectar", (self.demo,)))

    def _mostrar_panel(self):
        from .ventana import PanelFacturas
        if self.panel:
            self.panel.recargar_maestros()
            if self.panel_rec:
                self.panel_rec.pintar_ocs()
            if self.panel_arca:
                self.panel_arca.cruzar()  # con las OC recién traídas del ERP
            return
        for w in self.fr_principal.winfo_children():
            w.destroy()
        from .ventana_arca import PanelArca
        from .ventana_recepciones import PanelRecepciones
        pestanas = self.pestanas = ttk.Notebook(self.fr_principal)
        pestanas.pack(fill="both", expand=True, pady=(6, 0))
        self.panel = PanelFacturas(pestanas, self)
        self.panel_rec = PanelRecepciones(pestanas, self)
        pestanas.add(self.panel, text="   🧾  Facturas   ")
        pestanas.add(self.panel_rec, text="   📦  Recepciones   ")
        self.panel_arca = PanelArca(pestanas, self)
        pestanas.add(self.panel_arca, text="   🔎  Cruce con ARCA   ")
        self.b_actualizar.pack(side="right", padx=(0, 10))

    def mostrar_pestana(self, panel):
        if self.pestanas and panel:
            self.pestanas.select(panel)

    def _ver_registro(self):
        if self.txt_log.winfo_ismapped():
            self.txt_log.pack_forget()
            self.b_registro.config(text="Ver registro ▴")
        else:
            self.txt_log.pack(fill="x", padx=16, pady=(0, 4), side="bottom", before=self.fr_principal)
            self.b_registro.config(text="Ocultar registro ▾")

    # ---------- eventos del hilo ----------
    def log(self, msg):
        self.txt_log.configure(state="normal")
        self.txt_log.insert("end", f"[{datetime.now():%H:%M:%S}] {msg}\n")
        self.txt_log.see("end")
        self.txt_log.configure(state="disabled")
        self.lbl_ultimo.config(text=msg.strip().splitlines()[0][:200] if msg.strip() else "")

    def _procesar_eventos(self):
        try:
            while True:
                tipo, dato = self.eventos.get_nowait()
                if tipo == "log":
                    self.log(dato)
                elif tipo == "datos":
                    self.ocs, self.maestros = dato
                    self._mostrar_panel()
                    self.after(300, self._ncs_esperando)
                elif tipo == "sin_conexion":
                    if self.panel is None:
                        self._pantalla_inicio(f"No se pudo ingresar al ERP: {dato}\n"
                                              "Revisá usuario y clave en ⚙ Configuración y volvé a apretar Iniciar.")
                    else:
                        messagebox.showerror("ERP", f"No se pudo conectar con el ERP:\n\n{dato}", parent=self)
                elif tipo == "recalcular":
                    self.ocs = dato
                    if self.panel_rec:
                        self.panel_rec.pintar_ocs()
                elif tipo == "recepcion":
                    if self.panel_rec:
                        self.panel_rec.actualizar_item(*dato)
                elif tipo == "fila":
                    if self.panel:
                        self.panel.actualizar_item(*dato)
                elif tipo == "progreso":
                    destino = self.panel_rec if self.trabajo == "recepciones" else self.panel
                    if destino:
                        destino.progreso(*dato)
                elif tipo == "pregunta":
                    texto, listo, respuesta = dato
                    self.deiconify()
                    self.lift()
                    self.bell()
                    respuesta["si"] = messagebox.askyesno(
                        "El ERP pregunta", texto.strip() + "\n\nSí = registrar la factura igual.\n"
                        "No = no registrarla ahora (queda la OC sin factura para revisarla).", parent=self)
                    listo.set()
                elif tipo == "resumen":
                    texto, hubo_fallas = dato
                    (messagebox.showwarning if hubo_fallas else messagebox.showinfo)(
                        "Resultado de la carga", texto, parent=self)
                elif tipo == "listo":
                    self.ocupar(False)
                    self._sincronizar_contador(repetir=False)
                    if self.panel:
                        self.panel.terminado()
                    if self.panel_rec:
                        self.panel_rec.terminado()
                    self.trabajo = "facturas"
        except queue.Empty:
            pass
        self.after(150, self._procesar_eventos)

    def _ncs_esperando(self):
        """NC guardadas cuya OC ya tiene la factura (cargada por otro lado): se ofrece agregarlas ahora.
        Si la OC ya tiene pago o no está, el ERP no las acepta: se avisa para revisarlas a mano."""
        from datetime import date
        from .movimiento import Movimiento
        from .util import pesos
        listas, trabadas = [], []
        for oc_id, d in self.pendientes.todas().items():
            oc = next((o for o in self.ocs if o["id"] == oc_id), None)
            for nc in d["ncs"]:
                if not oc or oc["pagos"]:
                    trabadas.append((oc_id, d, nc, "ya tiene pago registrado" if oc else "ya no está en el ERP"))
                elif oc["nFacturas"] and oc["estado"] in ("Recibida", "Facturada"):
                    listas.append((oc_id, d, nc))
        if trabadas:
            messagebox.showwarning("Notas de crédito", "Estas notas de crédito estaban guardadas esperando la "
                                   "factura de su OC, pero el ERP ya no las acepta. Agregalas a mano:\n\n"
                                   + "\n".join(f"• {nc['numero']} {pesos(nc['total'])} → {d['oc_numero']} "
                                               f"({d['proveedor']}): {motivo}" for _, d, nc, motivo in trabadas)
                                   + "\n\nSe sacan de la lista de espera.", parent=self)
            for oc_id, _, nc, _ in trabadas:
                self.pendientes.quitar(oc_id, nc["numero"])
        if not listas or self.ocupado:
            return
        if not messagebox.askyesno("Notas de crédito", "Estas notas de crédito estaban esperando que su OC tenga "
                                   "la factura, y ya la tiene:\n\n"
                                   + "\n".join(f"• {nc['numero']} −{pesos(nc['total'])} → {d['oc_numero']} "
                                               f"({d['proveedor']})" for _, d, nc in listas)
                                   + "\n\n¿Las agrego ahora?", parent=self):
            return
        tareas = []
        for oc_id, d, nc in listas:
            try:
                fecha = date.fromisoformat(nc["fecha"])
            except (TypeError, ValueError):
                fecha = date.today()
            tareas.append({"mov": Movimiento(nc.get("mov_id") or f"NC{oc_id}{nc['numero']}", "FACTURA", 0, "", fecha,
                                             nc["total"], f"{d['proveedor']} {nc['numero']}"),
                           "oc_id": oc_id, "nc": nc})
        self.ocupar(True)
        self.trabajador.pedidos.put(("facturas", (tareas, self.demo, self.registro)))

    def ocupar(self, si: bool):
        # Sin el reloj de arena en toda la ventana: se sigue pudiendo usar (el avance se ve en la barra)
        self.ocupado = si
        self.b_actualizar.state(["disabled"] if si else ["!disabled"])

    def configuracion(self):
        DialogoConfig(self)

    def uso(self):
        from .ventana_uso import DialogoUso
        DialogoUso(self)

    def _sincronizar_contador(self, repetir=True):
        """Sube el contador de esta PC a GitHub en segundo plano (cada 10 minutos y al terminar cada carga)."""
        def correr():
            try:
                contador.sincronizar()
            except Exception:
                pass  # sin internet: se sube la próxima vez
        threading.Thread(target=correr, daemon=True).start()
        if repetir:
            self.after(10 * 60 * 1000, self._sincronizar_contador)

    def _salir(self, forzar=False):
        if self.ocupado and not forzar and not messagebox.askyesno(
                "Facturas IA", "Hay una carga en curso. Si cerrás ahora puede quedar a medias "
                               "(al volver a cargar se retoma la misma OC). ¿Cerrar igual?"):
            return
        self.trabajador.pedidos.put(("salir", ()))
        self.destroy()


class DialogoConfig(tk.Toplevel):
    """Configuración en pestañas: acceso al ERP, lectura con IA y carpeta de Google Drive (opcional)."""

    def __init__(self, app: App, primera_vez=False):
        super().__init__(app)
        self.app = app
        self.title("Configuración")
        self.transient(app)
        self.resizable(False, False)
        self.configure(bg=estilo.FONDO)
        estilo.encabezado(self, "Configuración", "Primero completá estos datos" if primera_vez else "")
        c = app.cfg
        self.v = {k: tk.StringVar(value=str(c.get(k) or "")) for k in
                  ("usuario_erp", "clave_erp", "responsable", "openai_api_key", "openai_modelo")}
        self.v["openai_modelo"].set(c.get("openai_modelo") or ia.MODELO)
        self.v_vis = tk.BooleanVar(value=bool(c.get("navegador_visible")))

        pestanas = ttk.Notebook(self)
        pestanas.pack(fill="both", expand=True, padx=16, pady=(14, 0))
        erp, fia, fdr, fpr = (ttk.Frame(pestanas, padding=(18, 14)) for _ in range(4))
        for marco, titulo in ((erp, "  ERP  "), (fia, "  IA (OpenAI)  "), (fdr, "  Google Drive  "),
                              (fpr, "  Actualizar  ")):
            marco.columnconfigure(1, weight=1)
            pestanas.add(marco, text=titulo)

        def campo(padre, fila, texto, clave, show="", ayuda=""):
            ttk.Label(padre, text=texto).grid(row=fila, column=0, sticky="w", padx=(0, 12))
            e = ttk.Entry(padre, textvariable=self.v[clave], width=46, show=show)
            e.grid(row=fila, column=1, sticky="we", pady=3)
            if ayuda:
                estilo.ayuda(e, ayuda)
            return e

        # --- ERP ---
        primero = campo(erp, 0, "Usuario", "usuario_erp", ayuda="Tal como figura en la lista de usuarios del ERP.")
        campo(erp, 1, "Clave", "clave_erp", show="•")
        campo(erp, 2, "Responsable de recepción", "responsable",
              ayuda="El nombre que figura en la recepción. Vacío = el usuario del ERP.")
        ttk.Checkbutton(erp, text="Mostrar el navegador mientras carga", variable=self.v_vis).grid(
            row=3, column=1, sticky="w", pady=(6, 0))

        # --- IA ---
        campo(fia, 0, "Clave de OpenAI", "openai_api_key", show="•",
              ayuda="Se crea en platform.openai.com › API keys (empieza con sk-).")
        campo(fia, 1, "Modelo", "openai_modelo", ayuda="gpt-6.1-terra: el recomendado (≈ US$ 0,006 por factura).\n"
                                                       "gpt-5.4-mini: parecido de precio y precisión.")
        self.lbl_ia = ttk.Label(fia, style="Suave.TLabel", wraplength=420, justify="left",
                                text="Cada factura cuesta centavos de dólar; la imagen se manda a OpenAI.")
        self.lbl_ia.grid(row=2, column=0, columnspan=2, sticky="w", pady=(10, 0))
        ttk.Button(fia, text="Probar conexión", command=self._probar).grid(row=3, column=1, sticky="e", pady=(8, 0))

        # --- Google Drive ---
        self._armar_drive(fdr)

        # --- Actualizar el programa desde GitHub ---
        ttk.Label(fpr, text=f"Versión instalada: {VERSION}", style="Negrita.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(fpr, text="Busca en GitHub si hay una versión nueva de FacturasIA. Si la hay, la baja, cierra el "
                            "programa y lo vuelve a abrir actualizado (la configuración y los datos no se tocan).",
                  style="Suave.TLabel", wraplength=470, justify="left").grid(row=1, column=0, columnspan=2,
                                                                            sticky="w", pady=(6, 10))
        self.b_actualizar_prog = ttk.Button(fpr, text="🔄  Buscar actualización", style="Principal.TButton",
                                            command=self._buscar_actualizacion)
        self.b_actualizar_prog.grid(row=2, column=0, sticky="w")
        self.barra_act = ttk.Progressbar(fpr, mode="determinate", maximum=1000)
        self.lbl_act = ttk.Label(fpr, wraplength=470, justify="left")
        self.lbl_act.grid(row=4, column=0, columnspan=2, sticky="w", pady=(8, 0))

        pie = ttk.Frame(self, padding=(16, 10, 16, 14))
        pie.pack(fill="x")
        estilo.ayuda(ttk.Label(pie, text="Se guarda en config.json, al lado del programa.", style="Suave.TLabel"),
                     str(config.ARCH_CONFIG)).pack(side="left")
        ttk.Button(pie, text="Cancelar", command=self.destroy).pack(side="right")
        ttk.Button(pie, text="Guardar", style="Principal.TButton", command=self._guardar).pack(side="right", padx=8)
        self.bind("<Return>", lambda e: self._guardar())
        self.update_idletasks()
        x = app.winfo_rootx() + (app.winfo_width() - self.winfo_width()) // 2
        y = app.winfo_rooty() + (app.winfo_height() - self.winfo_height()) // 3
        self.geometry(f"+{max(0, x)}+{max(0, y)}")
        self.grab_set()
        primero.focus_set()

    # ---------- Google Drive ----------
    def _armar_drive(self, f):
        ttk.Label(f, text="Opcional: las facturas escaneadas se toman de una carpeta de tu Drive. Al cargarlas "
                          "se mueven de «Por cargar» a «Cargadas».", style="Suave.TLabel", wraplength=470,
                  justify="left").grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 10))

        def renglon(fila, titulo):
            ttk.Label(f, text=titulo, style="Negrita.TLabel").grid(row=fila, column=0, sticky="nw", padx=(0, 12),
                                                                   pady=4)
            lbl = ttk.Label(f, wraplength=300, justify="left")
            lbl.grid(row=fila, column=1, sticky="w", pady=4)
            return lbl

        self.lbl_cred = renglon(1, "1. Credenciales")
        ttk.Button(f, text="Cargar archivo…", command=self._cargar_credenciales).grid(row=1, column=2, sticky="e")
        self.lbl_cuenta = renglon(2, "2. Cuenta")
        self.b_conectar = ttk.Button(f, text="Conectar con Google", command=self._conectar_google)
        self.b_conectar.grid(row=2, column=2, sticky="e")
        ttk.Label(f, text="3. Carpeta", style="Negrita.TLabel").grid(row=3, column=0, sticky="w", padx=(0, 12),
                                                                    pady=(4, 0))
        self.v_carpeta = tk.StringVar()
        e = ttk.Entry(f, textvariable=self.v_carpeta)
        e.grid(row=3, column=1, sticky="we", pady=(4, 0))
        estilo.ayuda(e, "Abrí la carpeta en drive.google.com y pegá acá el link de la barra del navegador.")
        self.b_carpeta = ttk.Button(f, text="Usar esta carpeta", command=self._elegir_carpeta)
        self.b_carpeta.grid(row=3, column=2, sticky="e", padx=(8, 0), pady=(4, 0))
        self.lbl_carpeta = ttk.Label(f, wraplength=440, justify="left")
        self.lbl_carpeta.grid(row=4, column=1, columnspan=2, sticky="w", pady=(4, 0))
        self.b_desconectar = ttk.Button(f, text="Desconectar Drive", style="Enlace.TButton", command=self._desconectar)
        self.b_desconectar.grid(row=5, column=0, sticky="w", pady=(12, 0))
        ttk.Label(f, text="Cómo crear las credenciales: ver LEEME.md (Google Drive).", style="Suave.TLabel").grid(
            row=5, column=1, columnspan=2, sticky="e", pady=(12, 0))
        self._pintar_drive()

    def _pintar_drive(self, msg: str = "", error=False):
        c = self.app.cfg
        cred = bool(c.get("google_client_id") and c.get("google_client_secret"))
        conectado = bool(c.get("google_refresh_token"))
        self.lbl_cred.config(text="✔ cargadas" if cred else "Falta el archivo de credenciales de Google Cloud.",
                             foreground=estilo.VERDE if cred else estilo.TEXTO_SUAVE)
        self.lbl_cuenta.config(text=f"✔ {c.get('google_cuenta') or 'conectada'}" if conectado else "Sin conectar.",
                               foreground=estilo.VERDE if conectado else estilo.TEXTO_SUAVE)
        self.b_conectar.state(["!disabled"] if cred else ["disabled"])
        self.b_carpeta.state(["!disabled"] if conectado else ["disabled"])
        if msg:
            self.lbl_carpeta.config(text=msg, foreground=estilo.ROJO if error else estilo.TEXTO_SUAVE)
        elif c.get("drive_carpeta_id"):
            self.lbl_carpeta.config(text=f"✔ {c.get('drive_carpeta_nombre')}  ›  «Por cargar» y «Cargadas»",
                                    foreground=estilo.VERDE)
        else:
            self.lbl_carpeta.config(text="")
        self.b_desconectar.state(["!disabled"] if cred or conectado else ["disabled"])

    def _guardar_drive(self, **datos):
        self.app.cfg.update(datos)
        config.guardar_config(self.app.cfg)

    def _cargar_credenciales(self):
        ruta = filedialog.askopenfilename(parent=self, title="Archivo de credenciales de Google (client_secret…json)",
                                          filetypes=[("Credenciales de Google", "*.json")])
        if not ruta:
            return
        try:
            cid, secreto = drive.credenciales_de_archivo(ruta)
        except drive.ErrorDrive as e:
            self._pintar_drive(str(e), error=True)
            return
        self._guardar_drive(google_client_id=cid, google_client_secret=secreto, google_refresh_token="",
                            google_cuenta="")
        self._pintar_drive("Credenciales cargadas: ahora apretá «Conectar con Google».")

    def _en_hilo(self, trabajo, al_terminar, texto):
        """Corre algo de red sin trabar la ventana; al_terminar(resultado, error) se llama en la ventana."""
        res = {}

        def correr():
            try:
                res["ok"] = trabajo()
            except Exception as e:
                res["error"] = e

        self.lbl_carpeta.config(text=texto, foreground=estilo.TEXTO_SUAVE)
        for b in (self.b_conectar, self.b_carpeta):
            b.state(["disabled"])
        hilo = threading.Thread(target=correr, daemon=True)
        hilo.start()

        def esperar():
            if hilo.is_alive():
                self.after(200, esperar)
            elif self.winfo_exists():
                al_terminar(res.get("ok"), res.get("error"))

        esperar()

    def _conectar_google(self):
        c = dict(self.app.cfg)

        def trabajo():
            token = drive.autorizar(c["google_client_id"], c["google_client_secret"])
            return token, drive.Drive({**c, "google_refresh_token": token}).usuario()

        def listo(res, error):
            if error:
                self._pintar_drive(str(error), error=True)
                return
            token, cuenta = res
            self._guardar_drive(google_refresh_token=token, google_cuenta=cuenta)
            self._pintar_drive("Conectado. Ahora pegá el link de la carpeta y apretá «Usar esta carpeta».")

        self._en_hilo(trabajo, listo, "Se abrió el navegador: elegí tu cuenta de Google y autorizá a FacturasIA…")

    def _elegir_carpeta(self):
        try:
            carpeta_id = drive.id_de_carpeta(self.v_carpeta.get())
        except drive.ErrorDrive as e:
            self._pintar_drive(str(e), error=True)
            return
        d = drive.Drive(dict(self.app.cfg))

        def trabajo():
            return d.carpeta(carpeta_id)["name"], d.subcarpetas(carpeta_id)

        def listo(res, error):
            if error:
                self._pintar_drive(str(error), error=True)
                return
            nombre, subs = res
            self._guardar_drive(drive_carpeta_id=carpeta_id, drive_carpeta_nombre=nombre, drive_subcarpetas=subs)
            self.v_carpeta.set("")
            self._pintar_drive()

        self._en_hilo(trabajo, listo, "Revisando la carpeta en Drive…")

    def _desconectar(self):
        if messagebox.askyesno("Google Drive", "¿Desconectar Google Drive de FacturasIA?\n(Los archivos de Drive no "
                                               "se tocan.)", parent=self):
            self._guardar_drive(google_client_id="", google_client_secret="", google_refresh_token="",
                                google_cuenta="", drive_carpeta_id="", drive_carpeta_nombre="", drive_subcarpetas={})
            self._pintar_drive()

    # ---------- actualizar el programa ----------
    def _buscar_actualizacion(self):
        from . import actualizar
        if self.app.ocupado:
            messagebox.showinfo("Actualizar", "Hay una carga en curso: actualizá cuando termine.", parent=self)
            return
        self.b_actualizar_prog.state(["disabled"])
        self.lbl_act.config(text="Buscando en GitHub…", foreground=estilo.TEXTO_SUAVE)
        res = {}

        def buscar():
            try:
                res["info"] = actualizar.hay_nueva()
            except Exception as e:
                res["error"] = e

        self._esperar_hilo(buscar, lambda: self._encontrada(res))

    def _encontrada(self, res):
        from . import actualizar
        self.b_actualizar_prog.state(["!disabled"])
        if "error" in res:
            self.lbl_act.config(text=f"✖ {res['error']}", foreground=estilo.ROJO)
            return
        info = res.get("info")
        if not info:
            self.lbl_act.config(text=f"✔ Ya tenés la última versión ({VERSION}).", foreground=estilo.VERDE)
            return
        notas = f"\n\nNovedades:\n{info['notas'].strip()}" if info["notas"].strip() else ""
        if not actualizar.es_exe():
            self.lbl_act.config(text=f"Hay una versión nueva ({info['version']}), pero esto no es el .exe: "
                                     "no se puede reemplazar solo.", foreground=estilo.ROJO)
            return
        if not messagebox.askyesno("Actualizar", f"Hay una versión nueva: {info['version']} (tenés {VERSION})."
                                   f"{notas}\n\nSe baja (unos {info['tamano'] // 1048576} MB), FacturasIA se cierra "
                                   "y se vuelve a abrir solo. ¿Actualizar ahora?", parent=self):
            self.lbl_act.config(text=f"Versión {info['version']} disponible.", foreground=estilo.TEXTO_SUAVE)
            return
        self.b_actualizar_prog.state(["disabled"])
        self.barra_act.grid(row=3, column=0, columnspan=2, sticky="we", pady=(10, 0))
        progreso, res2 = {"hecho": 0, "total": info["tamano"]}, {}

        def bajar():
            try:
                res2["nuevo"] = actualizar.bajar(info, lambda h, t: progreso.update(hecho=h, total=t or progreso["total"]))
            except Exception as e:
                res2["error"] = e

        def mostrar():
            if progreso["total"]:
                self.barra_act.config(value=int(progreso["hecho"] / progreso["total"] * 1000))
                self.lbl_act.config(text=f"Bajando la versión {info['version']}: "
                                         f"{progreso['hecho'] // 1048576} de {progreso['total'] // 1048576} MB…",
                                    foreground=estilo.TEXTO_SUAVE)

        def listo():
            if "error" in res2:
                self.b_actualizar_prog.state(["!disabled"])
                self.barra_act.grid_forget()
                self.lbl_act.config(text=f"✖ {res2['error']}", foreground=estilo.ROJO)
                return
            self.lbl_act.config(text="Listo: FacturasIA se cierra y se vuelve a abrir actualizado…",
                                foreground=estilo.VERDE)
            self.update()
            actualizar.reemplazar_y_reabrir(res2["nuevo"])
            self.app.after(800, lambda: self.app._salir(forzar=True))

        self._esperar_hilo(bajar, listo, mostrar)

    def _esperar_hilo(self, trabajo, al_terminar, mientras=None):
        hilo = threading.Thread(target=trabajo, daemon=True)
        hilo.start()

        def esperar():
            if hilo.is_alive():
                if mientras:
                    mientras()
                self.after(200, esperar)
            elif self.winfo_exists():
                al_terminar()

        esperar()

    # ---------- ERP e IA ----------
    def _valores(self) -> dict:
        d = {k: v.get().strip() for k, v in self.v.items()}
        d["openai_modelo"] = d["openai_modelo"] or ia.MODELO
        d["navegador_visible"] = self.v_vis.get()
        return d

    def _probar(self):
        """Prueba la clave de OpenAI en segundo plano (la ventana no se traba mientras espera)."""
        valores, res = self._valores(), {}

        def correr():
            try:
                res["ok"] = ia.probar(valores)
            except Exception as e:
                res["error"] = e

        self.lbl_ia.config(text="Probando con OpenAI…", foreground=estilo.TEXTO_SUAVE)
        hilo = threading.Thread(target=correr, daemon=True)
        hilo.start()

        def esperar():
            if hilo.is_alive():
                self.after(200, esperar)
            elif self.winfo_exists():
                if "ok" in res:
                    self.lbl_ia.config(text=f"✔ Conectado con OpenAI (modelo {res['ok']}).", foreground=estilo.VERDE)
                else:
                    self.lbl_ia.config(text=f"✖ {res['error']}", foreground=estilo.ROJO)

        esperar()

    def _guardar(self):
        d = self._valores()
        faltan = [n for k, n in (("usuario_erp", "usuario del ERP"), ("clave_erp", "clave del ERP"),
                                 ("openai_api_key", "clave de OpenAI")) if not d[k]]
        if faltan:
            messagebox.showerror("Configuración", "Falta completar: " + ", ".join(faltan) + ".", parent=self)
            return
        reabrir = (any(d[k] != (self.app.cfg.get(k) or "") for k in ("usuario_erp", "clave_erp"))
                   or d["navegador_visible"] != bool(self.app.cfg.get("navegador_visible")))
        self.app.cfg.update(d)
        config.guardar_config(self.app.cfg)
        self.app._mostrar_usuario()
        contador.definir_usuario(d["usuario_erp"])
        if reabrir:
            self.app.trabajador.pedidos.put(("_reiniciar", ()))  # la próxima conexión usa los datos nuevos
        self.destroy()


def main():
    App().mainloop()
