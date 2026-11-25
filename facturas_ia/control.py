"""La nota que identifica las OC cargadas por la app.

Cada OC lleva en la Nota: «CARGADO CON AUTOCARGA, ORDEN: F1a2b3c4d, OPERADOR: JUAN PEREZ». ORDEN es fijo por
factura (CUIT + tipo + número): al volver a cargar la misma factura se encuentra esa OC y se completa, sin
duplicar. También se reconocen las OC cargadas antes con AutoCarga («AUTOCARGA#F1a2b3c4d»), que usa el
mismo número para cada factura.
"""

MARCA = "CARGADO CON AUTOCARGA"


def nota(mov_id: str, operador: str) -> str:
    return f"{MARCA}, ORDEN: {mov_id}, OPERADOR: {operador}"


def etiqueta(mov_id: str) -> str:
    """Lo que se busca en la nota para saber que la OC es de esta factura."""
    return f"ORDEN: {mov_id},"


def es_de(nota_oc: str, mov_id: str) -> bool:
    # También las notas anteriores: «OP: …,» y la de AutoCarga «AUTOCARGA#…»
    return any(t in nota_oc for t in (etiqueta(mov_id), f"OP: {mov_id},", f"AUTOCARGA#{mov_id}"))


def de_autocarga(nota_oc: str) -> bool:
    """La OC la cargó esta app o AutoCarga (para alguna factura o gasto)."""
    return MARCA in nota_oc or "AUTOCARGA#" in nota_oc
