"""Aspecto de Facturas IA: colores, letras y estilos ttk compartidos por todas las ventanas.

Tema propio sobre 'clam' (el de Windows no deja cambiar colores de botones ni de la tabla).
Colores cálidos, como el ERP de Ribs al Río. También los controles propios: calendario para
las fechas y sugerencias mientras se escribe en las listas.
"""
import calendar
import tkinter as tk
import unicodedata
from datetime import date, datetime
from tkinter import ttk

FONDO = "#f6f3ef"
SUPERFICIE = "#ffffff"
BORDE = "#ddd5cc"
TEXTO = "#2b2622"
TEXTO_SUAVE = "#7a6e64"
MARCA = "#5d4037"        # marrón
MARCA_OSCURA = "#3e2723"
MARCA_CLARA = "#efe7e1"
SELECCION = "#d7c4b8"
VERDE = "#2e7d32"
VERDE_OSCURO = "#1b5e20"
ROJO = "#c62828"

LETRA = ("Segoe UI", 10)
LETRA_NEGRITA = ("Segoe UI Semibold", 10)
LETRA_TITULO = ("Segoe UI Semibold", 13)

# Color de fondo de cada estado en las tablas (suaves, para que el texto se lea bien)
FILA_OK = "#e6f4e4"
FILA_DUDOSO = "#fff3c9"
FILA_FALTA = "#fde3e1"
FILA_INCOMPLETO = "#ffe4c2"
FILA_GRIS = "#efefed"
FILA_LISTA = "#e9f1fb"


def aplicar(raiz: tk.Tk) -> None:
    raiz.configure(bg=FONDO)
    raiz.option_add("*Font", LETRA)
    raiz.option_add("*TCombobox*Listbox.font", LETRA)
    raiz.option_add("*TCombobox*Listbox.selectBackground", SELECCION)
    raiz.option_add("*TCombobox*Listbox.selectForeground", TEXTO)
    raiz.option_add("*Listbox.background", SUPERFICIE)
    raiz.option_add("*Listbox.selectBackground", SELECCION)
    raiz.option_add("*Listbox.selectForeground", TEXTO)
    raiz.option_add("*Listbox.relief", "flat")
    raiz.option_add("*Listbox.highlightThickness", 1)
    raiz.option_add("*Listbox.highlightColor", BORDE)
    raiz.option_add("*Toplevel.background", FONDO)
    s = ttk.Style(raiz)
    s.theme_use("clam")
    s.configure(".", background=FONDO, foreground=TEXTO, font=LETRA, bordercolor=BORDE, lightcolor=FONDO,
                darkcolor=FONDO, troughcolor=MARCA_CLARA, focuscolor=MARCA, selectbackground=SELECCION,
                selectforeground=TEXTO, insertcolor=TEXTO)
    s.configure("TFrame", background=FONDO)
    s.configure("Tarjeta.TFrame", background=SUPERFICIE)
    s.configure("TLabel", background=FONDO)
    s.configure("Suave.TLabel", foreground=TEXTO_SUAVE)
    s.configure("Titulo.TLabel", font=LETRA_TITULO)
    s.configure("Negrita.TLabel", font=LETRA_NEGRITA)
    s.configure("TLabelframe", background=FONDO, bordercolor=BORDE, relief="solid")
    s.configure("TLabelframe.Label", background=FONDO, foreground=MARCA, font=LETRA_NEGRITA)

    # Botones: común (blanco con borde), principal (marrón), cargar (verde), en el encabezado
    s.configure("TButton", background=SUPERFICIE, foreground=TEXTO, bordercolor=BORDE, padding=(12, 5),
                relief="flat", lightcolor=SUPERFICIE, darkcolor=SUPERFICIE, focusthickness=0)
    s.map("TButton", background=[("disabled", "#f1ece7"), ("pressed", MARCA_CLARA), ("active", MARCA_CLARA)],
          foreground=[("disabled", "#b5aca4")], bordercolor=[("disabled", "#e4ddd6"), ("active", MARCA)],
          lightcolor=[("disabled", "#f1ece7")], darkcolor=[("disabled", "#f1ece7")])
    for nombre, color, oscuro in (("Principal", MARCA, MARCA_OSCURA), ("Cargar", VERDE, VERDE_OSCURO)):
        s.configure(f"{nombre}.TButton", background=color, foreground="white", bordercolor=color,
                    lightcolor=color, darkcolor=color, font=LETRA_NEGRITA, padding=(16, 6))
        s.map(f"{nombre}.TButton", background=[("disabled", "#cfc7c0"), ("pressed", oscuro), ("active", oscuro)],
              foreground=[("disabled", "#f4f1ee")], bordercolor=[("disabled", "#cfc7c0"), ("active", oscuro)])
    s.configure("Acceso.TButton", background=SUPERFICIE, padding=(14, 8), anchor="w", justify="left")
    s.configure("Encabezado.TButton", background=MARCA, foreground="white", bordercolor=MARCA_OSCURA,
                lightcolor=MARCA, darkcolor=MARCA, padding=(10, 4))
    s.map("Encabezado.TButton", background=[("active", MARCA_OSCURA)], bordercolor=[("active", "white")])
    s.configure("Enlace.TButton", background=FONDO, foreground=MARCA, bordercolor=FONDO, lightcolor=FONDO,
                darkcolor=FONDO, padding=(4, 2))
    s.map("Enlace.TButton", background=[("active", MARCA_CLARA)], bordercolor=[("active", MARCA_CLARA)])

    # Campos
    for w in ("TEntry", "TCombobox"):
        s.configure(w, fieldbackground=SUPERFICIE, background=SUPERFICIE, bordercolor=BORDE, lightcolor=SUPERFICIE,
                    darkcolor=SUPERFICIE, padding=(6, 4), arrowcolor=MARCA)
        s.map(w, bordercolor=[("focus", MARCA)], lightcolor=[("focus", MARCA)],
              fieldbackground=[("readonly", SUPERFICIE), ("disabled", FONDO)])
        # Valor que no está en la lista (borde rojo)
        s.configure(f"Error.{w}", fieldbackground="#fff5f5", bordercolor=ROJO, lightcolor=ROJO, darkcolor=ROJO)
    s.configure("TCheckbutton", background=FONDO, indicatorbackground=SUPERFICIE, indicatorforeground=MARCA)
    s.map("TCheckbutton", background=[("active", FONDO)], indicatorbackground=[("selected", SUPERFICIE)])
    s.configure("TRadiobutton", background=FONDO, indicatorbackground=SUPERFICIE, indicatorforeground=MARCA)
    s.map("TRadiobutton", background=[("active", FONDO)])
    s.configure("Encabezado.TCheckbutton", background=MARCA_OSCURA, foreground="white",
                indicatorbackground=SUPERFICIE, indicatorforeground=MARCA)
    s.map("Encabezado.TCheckbutton", background=[("active", MARCA_OSCURA)])

    # Tablas
    s.configure("Treeview", background=SUPERFICIE, fieldbackground=SUPERFICIE, foreground=TEXTO, rowheight=28,
                bordercolor=BORDE, lightcolor=SUPERFICIE, darkcolor=SUPERFICIE)
    s.map("Treeview", background=[("selected", SELECCION)], foreground=[("selected", TEXTO)])
    s.configure("Treeview.Heading", background=MARCA_CLARA, foreground=MARCA_OSCURA, font=LETRA_NEGRITA,
                relief="flat", padding=(6, 6), bordercolor=BORDE, lightcolor=MARCA_CLARA, darkcolor=MARCA_CLARA)
    s.map("Treeview.Heading", background=[("active", SELECCION)])
    for sb in ("TScrollbar", "Vertical.TScrollbar", "Horizontal.TScrollbar"):
        s.configure(sb, background=SELECCION, troughcolor=MARCA_CLARA, bordercolor=MARCA_CLARA, arrowcolor=MARCA,
                    lightcolor=SELECCION, darkcolor=SELECCION, gripcount=0, arrowsize=12)
        s.map(sb, background=[("active", "#c4ab9c")])
    s.configure("TSeparator", background=BORDE)
    poner_icono(raiz)


def texto_log(padre, alto=8) -> tk.Text:
    return tk.Text(padre, height=alto, state="disabled", font=("Consolas", 9), bg=SUPERFICIE, fg=TEXTO,
                   relief="flat", highlightthickness=1, highlightbackground=BORDE, padx=8, pady=6)


def encabezado(padre, titulo: str, subtitulo: str = "") -> tk.Frame:
    """Franja marrón de arriba de cada ventana. Devuelve el marco (se le pueden agregar cosas a la derecha)."""
    f = tk.Frame(padre, bg=MARCA_OSCURA, padx=16, pady=10)
    f.pack(fill="x")
    tk.Label(f, text=titulo, bg=MARCA_OSCURA, fg="white", font=("Segoe UI Semibold", 15)).pack(side="left")
    if subtitulo:
        tk.Label(f, text=subtitulo, bg=MARCA_OSCURA, fg="#d7c4b8", font=LETRA).pack(side="left", padx=(12, 0),
                                                                                     pady=(5, 0))
    return f


def tarjeta(padre, icono: str, titulo: str, detalle: str, comando, texto_ayuda: str = "") -> tk.Frame:
    """Acceso grande (ícono, título y una línea de explicación) que se resalta al pasar el mouse."""
    f = tk.Frame(padre, bg=SUPERFICIE, highlightthickness=1, highlightbackground=BORDE, cursor="hand2",
                 padx=12, pady=8)
    ic = tk.Label(f, text=icono, bg=SUPERFICIE, fg=MARCA, font=("Segoe UI Emoji", 16))
    ic.grid(row=0, column=0, rowspan=2, padx=(0, 10))
    t = tk.Label(f, text=titulo, bg=SUPERFICIE, fg=TEXTO, font=LETRA_NEGRITA, anchor="w")
    t.grid(row=0, column=1, sticky="w")
    d = tk.Label(f, text=detalle, bg=SUPERFICIE, fg=TEXTO_SUAVE, font=("Segoe UI", 9), anchor="w")
    d.grid(row=1, column=1, sticky="w")
    partes = (f, ic, t, d)

    def color(fondo, borde):
        f.config(highlightbackground=borde)
        for w in partes:
            w.config(bg=fondo)

    for w in partes:
        w.bind("<Button-1>", lambda e: comando())
        w.bind("<Enter>", lambda e: color(MARCA_CLARA, MARCA))
        w.bind("<Leave>", lambda e: color(SUPERFICIE, BORDE))
    if texto_ayuda:
        Ayuda(f, texto_ayuda)
    return f


def pastilla_modo(padre, demo: bool) -> tk.Label:
    lbl = tk.Label(padre, font=("Segoe UI Semibold", 10), padx=10, pady=3)
    actualizar_pastilla(lbl, demo)
    return lbl


def actualizar_pastilla(lbl: tk.Label, demo: bool) -> None:
    lbl.config(text="● MODO PRUEBA (Demo)" if demo else "● MODO REAL", bg=VERDE if demo else ROJO, fg="white")


class Ayuda:
    """Cartelito que aparece al dejar el mouse sobre un control."""

    def __init__(self, widget, texto: str):
        self.widget, self.texto, self.ventana, self._id = widget, texto, None, None
        widget.bind("<Enter>", lambda e: self._programar(), add="+")
        widget.bind("<Leave>", lambda e: self._ocultar(), add="+")
        widget.bind("<ButtonPress>", lambda e: self._ocultar(), add="+")

    def _programar(self):
        self._ocultar()
        self._id = self.widget.after(450, self._mostrar)

    def _mostrar(self):
        x = self.widget.winfo_rootx() + 10
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        self.ventana = tk.Toplevel(self.widget)
        self.ventana.wm_overrideredirect(True)
        self.ventana.wm_geometry(f"+{x}+{y}")
        tk.Label(self.ventana, text=self.texto, bg="#3b332e", fg="white", font=("Segoe UI", 9), padx=8, pady=5,
                 justify="left", wraplength=340).pack()

    def _ocultar(self):
        if self._id:
            self.widget.after_cancel(self._id)
            self._id = None
        if self.ventana:
            self.ventana.destroy()
            self.ventana = None


def ayuda(widget, texto: str):
    Ayuda(widget, texto)
    return widget


def _sin_acentos(t: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", t.upper()) if unicodedata.category(c) != "Mn")


def _afuera(widget, popup, e) -> bool:
    """El clic fue fuera del campo y fuera de la ventanita."""
    w = widget.winfo_containing(e.x_root, e.y_root)
    while w is not None:
        if w in (widget, popup):
            return False
        w = w.master
    return True


class _Emergente:
    """Ventanita sin bordes debajo de un campo, que se cierra con Esc o con un clic afuera."""

    def __init__(self, campo):
        self.campo = campo
        self.top = None

    def abierta(self) -> bool:
        return self.top is not None

    def abrir(self) -> tk.Toplevel:
        self.cerrar()
        self.top = tk.Toplevel(self.campo)
        self.top.wm_overrideredirect(True)
        self.top.attributes("-topmost", True)
        self.top.configure(bg=BORDE, padx=1, pady=1)
        self.top.geometry(f"+{self.campo.winfo_rootx()}+{self.campo.winfo_rooty() + self.campo.winfo_height() + 2}")
        self._clic = self.campo.winfo_toplevel().bind("<Button-1>", self._clic_afuera, add="+")
        return self.top

    def _clic_afuera(self, e):
        if self.top and _afuera(self.campo, self.top, e):
            self.cerrar()

    def cerrar(self):
        if self.top:
            self.top.destroy()
            self.top = None
            try:
                self.campo.winfo_toplevel().unbind("<Button-1>", self._clic)
            except tk.TclError:
                pass


MESES = ("Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Septiembre", "Octubre",
         "Noviembre", "Diciembre")


class Calendario(_Emergente):
    """Al hacer clic en un campo de fecha (dd/mm/aaaa) aparece un calendario para elegirla.
    Igual se puede escribir la fecha a mano."""

    def __init__(self, campo: ttk.Entry, variable: tk.StringVar):
        super().__init__(campo)
        self.var = variable
        campo.bind("<Button-1>", lambda e: self.campo.after(10, self.mostrar), add="+")
        campo.bind("<Escape>", lambda e: self.cerrar(), add="+")
        campo.bind("<Tab>", lambda e: self.cerrar(), add="+")
        campo.bind("<KeyRelease>", lambda e: self.abierta() and self._leer() and self._dibujar(), add="+")

    def _leer(self) -> bool:
        try:
            self.elegida = datetime.strptime(self.var.get().strip(), "%d/%m/%Y").date()
            self.mes = self.elegida.replace(day=1)
            return True
        except ValueError:
            return False

    def mostrar(self):
        if self.campo.instate(["disabled"]):
            return
        if not self._leer():
            self.elegida, self.mes = None, date.today().replace(day=1)
        top = self.abrir()
        self.cuerpo = tk.Frame(top, bg=SUPERFICIE, padx=8, pady=6)
        self.cuerpo.pack()
        self._dibujar()

    def _mover(self, meses: int):
        a, m = divmod(self.mes.year * 12 + self.mes.month - 1 + meses, 12)
        self.mes = date(a, m + 1, 1)
        self._dibujar()

    def _elegir(self, d: date):
        self.var.set(d.strftime("%d/%m/%Y"))
        self.cerrar()
        self.campo.focus_set()
        self.campo.icursor("end")

    def _dibujar(self):
        if not self.top:
            return
        for w in self.cuerpo.winfo_children():
            w.destroy()
        c = self.cuerpo
        flecha = dict(bg=SUPERFICIE, fg=MARCA, font=("Segoe UI Semibold", 11), cursor="hand2", padx=6)
        izq = tk.Label(c, text="‹", **flecha)
        izq.grid(row=0, column=0)
        izq.bind("<Button-1>", lambda e: self._mover(-1))
        tk.Label(c, text=f"{MESES[self.mes.month - 1]} {self.mes.year}", bg=SUPERFICIE, fg=TEXTO,
                 font=LETRA_NEGRITA).grid(row=0, column=1, columnspan=5)
        der = tk.Label(c, text="›", **flecha)
        der.grid(row=0, column=6)
        der.bind("<Button-1>", lambda e: self._mover(1))
        for i, d in enumerate(("Lu", "Ma", "Mi", "Ju", "Vi", "Sá", "Do")):
            tk.Label(c, text=d, bg=SUPERFICIE, fg=TEXTO_SUAVE, font=("Segoe UI", 8), width=3).grid(row=1, column=i)
        hoy = date.today()
        for fila, semana in enumerate(calendar.Calendar().monthdatescalendar(self.mes.year, self.mes.month)):
            for col, d in enumerate(semana):
                elegido, es_hoy = d == self.elegida, d == hoy
                lbl = tk.Label(c, text=str(d.day), width=3, pady=3, cursor="hand2",
                               font=LETRA_NEGRITA if es_hoy or elegido else ("Segoe UI", 9),
                               bg=MARCA if elegido else (MARCA_CLARA if es_hoy else SUPERFICIE),
                               fg="white" if elegido else (TEXTO if d.month == self.mes.month else "#c2b8af"))
                lbl.grid(row=fila + 2, column=col, padx=1, pady=1)
                lbl.bind("<Button-1>", lambda e, d=d: self._elegir(d))
                if not elegido:
                    fondo = lbl.cget("bg")
                    lbl.bind("<Enter>", lambda e, w=lbl: w.config(bg=SELECCION))
                    lbl.bind("<Leave>", lambda e, w=lbl, f=fondo: w.config(bg=f))
        boton_hoy = tk.Label(c, text="Hoy", bg=SUPERFICIE, fg=MARCA, font=LETRA_NEGRITA, cursor="hand2")
        boton_hoy.grid(row=9, column=0, columnspan=7, pady=(4, 0))
        boton_hoy.bind("<Button-1>", lambda e: self._elegir(hoy))


def campo_fecha(padre, variable: tk.StringVar, width=11) -> ttk.Entry:
    """Campo dd/mm/aaaa con calendario al hacer clic."""
    e = ttk.Entry(padre, textvariable=variable, width=width)
    Calendario(e, variable)
    return e


class Sugerencias(_Emergente):
    """Mientras se escribe en una lista desplegable, muestra debajo las opciones que coinciden
    (por cualquier parte del texto, sin importar mayúsculas ni acentos), sin tener que apretar la flecha.

    ↓/↑ para moverse, Enter o Tab para elegir, Esc para cerrar. Las opciones salen de combo['values'].
    estricto: el valor tiene que ser de la lista (si coincide una sola opción, se completa sola; si no,
    el campo queda en rojo).
    """

    def __init__(self, combo: ttk.Combobox, estricto=False, maximo=12):
        super().__init__(combo)
        self.estricto, self.maximo, self.lista = estricto, maximo, None
        self.estilo = str(combo.cget("style")) or "TCombobox"
        if str(combo.cget("state")) == "readonly":
            combo.config(state="normal")
        combo.bind("<KeyRelease>", self._tecla, add="+")
        combo.bind("<Down>", lambda e: self._mover(1), add="+")
        combo.bind("<Up>", lambda e: self._mover(-1), add="+")
        combo.bind("<Return>", self._enter, add="+")
        combo.bind("<Tab>", self._enter, add="+")
        combo.bind("<Escape>", lambda e: self.cerrar(), add="+")
        combo.bind("<FocusOut>", lambda e: combo.after(200, self._salio), add="+")
        combo.bind("<<ComboboxSelected>>", lambda e: (self.cerrar(), self._marcar()), add="+")

    def _opciones(self) -> list[str]:
        return [str(v) for v in self.campo.cget("values")]

    def _coinciden(self, texto: str) -> list[str]:
        palabras = _sin_acentos(texto).split()
        todas = [(o, _sin_acentos(o)) for o in self._opciones()]
        ok = [(o, n) for o, n in todas if all(p in n for p in palabras)]
        t = _sin_acentos(texto.strip())
        ok.sort(key=lambda x: (not x[1].startswith(t), x[1]))  # primero las que empiezan igual
        return [o for o, _ in ok]

    def _tecla(self, e):
        if e.keysym in ("Down", "Up", "Return", "Tab", "Escape", "Shift_L", "Shift_R", "Control_L", "Control_R"):
            return
        texto = self.campo.get()
        self.campo.config(style=self.estilo)
        if not texto.strip():
            self.cerrar()
            return
        self._mostrar(self._coinciden(texto))

    def _mostrar(self, opciones: list[str]):
        if not opciones:
            self.cerrar()
            return
        if not self.abierta():
            top = self.abrir()
            self.lista = tk.Listbox(top, height=1, activestyle="none", exportselection=False, relief="flat",
                                    highlightthickness=0, bg=SUPERFICIE, selectbackground=SELECCION,
                                    selectforeground=TEXTO, font=LETRA, cursor="hand2")
            self.lista.pack(fill="both", expand=True)
            self.lista.bind("<ButtonRelease-1>", lambda e: self._elegir())
            self.lista.bind("<Motion>", lambda e: self._marcar_fila(self.lista.nearest(e.y)))
        self.lista.delete(0, "end")
        for o in opciones[:self.maximo]:
            self.lista.insert("end", o)
        if len(opciones) > self.maximo:
            self.lista.insert("end", f"… y {len(opciones) - self.maximo} más (seguí escribiendo)")
        self.lista.config(height=min(len(opciones), self.maximo + 1),
                          width=max(self.campo.winfo_width() // 7, max(len(o) for o in opciones[:self.maximo]) + 2))
        self._marcar_fila(0)

    def _marcar_fila(self, i: int):
        if self.lista and 0 <= i < self.lista.size():
            self.lista.selection_clear(0, "end")
            self.lista.selection_set(i)
            self.lista.see(i)

    def _mover(self, paso: int):
        if not self.abierta():
            self._mostrar(self._coinciden(self.campo.get()) if self.campo.get().strip() else self._opciones())
            return "break"
        sel = self.lista.curselection()
        self._marcar_fila(max(0, min((sel[0] if sel else -1) + paso, self.lista.size() - 1)))
        return "break"

    def _enter(self, e):
        if self.abierta():
            self._elegir()
            return "break" if e.keysym == "Return" else None
        return None

    def _elegir(self):
        sel = self.lista.curselection() if self.lista else ()
        valor = self.lista.get(sel[0]) if sel else ""
        self.cerrar()
        if not valor or valor.startswith("… y "):
            return
        self.campo.set(valor)
        self.campo.icursor("end")
        self.campo.config(style=self.estilo)
        self.campo.event_generate("<<ComboboxSelected>>")

    def cerrar(self):
        super().cerrar()
        self.lista = None

    def _salio(self):
        foco = self.campo.focus_get()
        if self.abierta() and (foco is None or foco.winfo_toplevel() is self.top):
            return  # el foco pasó a la lista de sugerencias (se está eligiendo con el mouse)
        self.cerrar()
        self._marcar(al_salir=True)

    def _marcar(self, al_salir=False):
        """En una lista estricta: completa si hay una sola opción posible; si no es de la lista, borde rojo."""
        if not self.estricto:
            return
        texto = self.campo.get()
        if not texto or texto in self._opciones():
            self.campo.config(style=self.estilo)
            return
        if al_salir:
            unica = self._coinciden(texto)
            if len(unica) == 1:
                self.campo.set(unica[0])
                self.campo.config(style=self.estilo)
                self.campo.event_generate("<<ComboboxSelected>>")
                return
        self.campo.config(style="Error." + self.estilo)


def sugerencias(combo: ttk.Combobox, estricto=False) -> ttk.Combobox:
    Sugerencias(combo, estricto)
    return combo


def poner_icono(ventana) -> None:
    """Ícono de la ventana: cuadrado marrón con 'AC' (dibujado, sin archivos aparte)."""
    try:
        img = tk.PhotoImage(master=ventana, width=32, height=32)
        img.put(MARCA, to=(0, 0, 32, 32))
        for x0, y0, x1, y1 in _LETRAS_ICONO:
            img.put("white", to=(x0, y0, x1, y1))
        ventana.iconphoto(True, img)
        ventana._icono = img  # que no lo borre el recolector
    except tk.TclError:
        pass


# 'A' y 'C' en bloques de píxeles (32×32)
_LETRAS_ICONO = [
    (5, 10, 8, 23), (12, 10, 15, 23), (8, 8, 12, 11), (8, 15, 12, 17),          # A
    (18, 10, 21, 22), (20, 8, 27, 11), (20, 21, 27, 24),                         # C
]
