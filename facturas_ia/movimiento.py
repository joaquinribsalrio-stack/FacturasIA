"""Lo que se carga en el ERP: una factura de proveedor vista como un "movimiento" (id fijo, fecha e importe)."""
from dataclasses import dataclass
from datetime import date


@dataclass
class Movimiento:
    id: str          # identificador estable de la factura (va en la nota de la OC)
    pestana: str     # origen ("FACTURA")
    fila: int        # sin uso en esta app
    centro: str
    fecha: date
    importe: float   # positivo
    concepto: str
