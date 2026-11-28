"""Open Food Facts bajo demanda (Doc 7): mapeo puro del producto y cliente HTTP.

El mapeo no inventa: lo que OFF no trae, o trae en una forma rara, queda vacio. El cliente nunca
lanza: ante cualquier falla devuelve `None` y el alta sigue pidiendo solo EAN y nombre.
"""

import logging
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import httpx

log = logging.getLogger(__name__)

URL = "https://world.openfoodfacts.org/api/v2/product/{ean}.json"
CAMPOS = "code,product_name,product_name_es,generic_name,brands,quantity,image_front_url"

_TAMANO = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*(g|gr|kg|ml|cl|l|lt)\s*$", re.IGNORECASE)
_UNIDAD = {"g": "g", "gr": "g", "kg": "kg", "ml": "ml", "cl": "ml", "l": "l", "lt": "l"}


@dataclass(frozen=True)
class ProductoOff:
    ean: str
    nombre: str
    marca: str | None
    tamano_valor: Decimal | None
    tamano_unidad: str | None
    imagen_url: str | None
    crudo: dict


def _texto(valor: Any) -> str | None:
    if not isinstance(valor, str):
        return None
    valor = valor.strip()
    return valor or None


def _tamano(quantity: Any) -> tuple[Decimal | None, str | None]:
    m = _TAMANO.match(quantity) if isinstance(quantity, str) else None
    if not m:
        return None, None
    valor = Decimal(m.group(1).replace(",", "."))
    unidad = m.group(2).lower()
    if unidad == "cl":
        valor *= 10
    return valor, _UNIDAD[unidad]


def mapear(ean: str, payload: dict) -> ProductoOff | None:
    """Producto de OFF a nuestros campos; `None` si OFF no lo tiene o no trae nombre."""
    if payload.get("status") != 1 or not isinstance(payload.get("product"), dict):
        return None
    p = payload["product"]
    nombre = _texto(p.get("product_name_es")) or _texto(p.get("product_name"))
    nombre = nombre or _texto(p.get("generic_name"))
    if not nombre:
        return None
    marcas = _texto(p.get("brands"))
    marca = _texto(marcas.split(",")[0]) if marcas else None
    valor, unidad = _tamano(p.get("quantity"))
    return ProductoOff(
        ean=ean,
        nombre=nombre,
        marca=marca,
        tamano_valor=valor,
        tamano_unidad=unidad,
        imagen_url=_texto(p.get("image_front_url")),
        crudo=p,
    )


async def consultar(
    ean: str,
    *,
    user_agent: str,
    timeout: float,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict | None:
    """Pide el EAN a OFF. `None` ante timeout, error de red, status que no sea 200 (salvo el 404
    con `status: 0` en el cuerpo, que es "no lo tiene") o JSON roto."""
    try:
        async with httpx.AsyncClient(
            transport=transport, timeout=timeout, headers={"User-Agent": user_agent}
        ) as http:
            r = await http.get(URL.format(ean=ean), params={"fields": CAMPOS})
        if r.status_code not in (200, 404):
            return None
        cuerpo = r.json()
        if not isinstance(cuerpo, dict):
            return None
        if r.status_code == 404 and cuerpo.get("status") != 0:
            return None
        return cuerpo
    except Exception:
        log.warning("consulta a OFF fallida para %s", ean, exc_info=True)
        return None
