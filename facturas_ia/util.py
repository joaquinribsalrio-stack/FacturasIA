"""Constantes y formatos compartidos."""
from datetime import date, datetime

CENTROS = ["AJO", "NYMA", "TUYA", "CDC"]
MEDIOS = ["Transferencia", "Efectivo", "Cheque", "eCheq", "Tarjeta de crédito"]


def pesos(x: float) -> str:
    return "$" + f"{x:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def parse_fecha(txt: str) -> date:
    return datetime.strptime(txt.strip(), "%d/%m/%Y").date()
