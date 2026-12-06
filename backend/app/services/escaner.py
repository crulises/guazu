"""Lectura del escáner del cliente: sucursales que se pueden ofrecer y precio por EAN.

La ubicación del cliente solo entra en `cercanas`, para comparar distancias: no se escribe en la
base ni en logs. De un escaneo queda la sucursal considerada, cómo se eligió y la precisión del
GPS en metros.

Nada de acá devuelve costo, margen ni stock, ni consulta fuentes externas. La oferta se resuelve
al leer, así empieza y termina sola.
"""

from typing import Any
from uuid import UUID

import asyncpg

from app.services import catalogo, config
from app.services.ean import candidatos
from app.services.reglas import ReglaError
from app.tenant import tx_negocio

MAXIMO_CERCANAS = 20
_PRECISION_TOPE = 1_000_000  # metros: más que eso no dice nada y no hace falta guardarlo

# Sucursales completas y solo sus columnas públicas. Es la única consulta que mira varios
# negocios a la vez, por eso corre fuera de `tx_negocio`.
_COLUMNAS = "s.id, s.negocio_id, n.nombre as negocio, s.nombre, s.direccion"
_COMPLETAS = """
    from sucursales s join negocios n on n.id = s.negocio_id
    where s.activa and n.activo and s.ubicacion is not null and length(btrim(s.nombre)) > 0
"""
# Longitud en $1 y latitud en $2.
_PUNTO = "st_setsrid(st_makepoint($1, $2), 4326)::geography"


async def _sucursal_unica(pool: asyncpg.Pool) -> dict[str, Any] | None:
    """La sucursal completa cuando hay una sola en todo el sistema: se usa sin elegir."""
    filas = await pool.fetch(f"select {_COLUMNAS} {_COMPLETAS} limit 2")  # noqa: S608
    return dict(filas[0]) if len(filas) == 1 else None


async def cercanas(
    pool: asyncpg.Pool, lat: float, lng: float, precision_m: float | None
) -> dict[str, Any]:
    """Las sucursales dentro del radio, de la más cercana a la más lejana. Un GPS impreciso lo
    amplía hasta un tope; peor que el máximo, o sin ninguna adentro, `confiable` es falso y la
    sucursal se elige a mano."""
    radio = await config.leer(pool, "ubicacion_radio_m")
    ampliacion = await config.leer(pool, "ubicacion_ampliacion_max_m")
    maxima = await config.leer(pool, "ubicacion_precision_max_m")
    filas: list[asyncpg.Record] = []
    if precision_m is None or precision_m <= maxima:
        filas = await pool.fetch(
            f"select {_COLUMNAS}, st_distance(s.ubicacion, {_PUNTO}) as distancia_m"  # noqa: S608
            f" {_COMPLETAS} and st_dwithin(s.ubicacion, {_PUNTO}, $3)"
            " order by distancia_m, s.id limit $4",
            lng,
            lat,
            float(radio + min(precision_m or 0, ampliacion)),
            MAXIMO_CERCANAS,
        )
    return {
        "confiable": bool(filas),
        "sucursales": [{**dict(f), "distancia_m": round(f["distancia_m"])} for f in filas],
        "unica": await _sucursal_unica(pool),
    }


async def listado(pool: asyncpg.Pool, usuario_id: UUID) -> dict[str, Any]:
    """Todas las sucursales completas, para elegir a mano, y cuál fue la del último escaneo de
    este usuario (si sigue completa)."""
    filas = await pool.fetch(
        f"select {_COLUMNAS} {_COMPLETAS} order by lower(n.nombre), lower(s.nombre), s.id"  # noqa: S608
    )
    ultima = await pool.fetchval(
        "select sucursal_id from escaneos where usuario_id = $1 order by created_at desc limit 1",
        usuario_id,
    )
    return {
        "sucursales": [dict(f) for f in filas],
        "ultima_id": ultima if any(f["id"] == ultima for f in filas) else None,
    }


async def _producto(conn: asyncpg.Connection, negocio_id: UUID, ean: str) -> asyncpg.Record | None:
    """El producto del negocio con ese EAN o su equivalente; si hay dos, el activo y el exacto."""
    return await conn.fetchrow(
        """
        select p.id, p.nombre, p.marca, p.activo, c.imagen_url, v.precio_centavos
        from productos p
        left join catalogo_global c on c.id = p.catalogo_id
        left join precios_vigentes v on v.producto_id = p.id and v.negocio_id = p.negocio_id
        where p.negocio_id = $1 and p.ean = any($2::text[])
        order by p.activo desc, (p.ean = $3) desc limit 1
        """,
        negocio_id,
        candidatos(ean),
        ean,
    )


async def _oferta(
    conn: asyncpg.Connection, negocio_id: UUID, sucursal_id: UUID, producto_id: UUID
) -> asyncpg.Record | None:
    """La oferta vigente en esa sucursal. La base impide que haya dos a la vez."""
    return await conn.fetchrow(
        """
        select id, precio_centavos, hasta from promociones
        where negocio_id = $1 and sucursal_id = $2 and producto_id = $3
          and desde <= now() and (hasta is null or now() < hasta)
        """,
        negocio_id,
        sucursal_id,
        producto_id,
    )


async def escanear(
    pool: asyncpg.Pool,
    *,
    usuario_id: UUID,
    sucursal_id: UUID,
    crudo: str,
    modo: str,
    precision_m: float | None,
) -> dict[str, Any]:
    """El precio de un EAN en una sucursal. Registra siempre el escaneo, también cuando el
    producto no está o no tiene precio. La oferta aplica solo si es menor que el precio vigente,
    o si no hay vigente."""
    ean = catalogo.ean_valido(crudo)
    fila = await pool.fetchrow(
        f"select {_COLUMNAS} {_COMPLETAS} and s.id = $1",  # noqa: S608
        sucursal_id,
    )
    if fila is None:
        raise ReglaError("sucursal_no_disponible")
    sucursal = dict(fila)
    negocio_id = sucursal["negocio_id"]
    async with tx_negocio(pool, negocio_id) as conn:
        producto = await _producto(conn, negocio_id, ean)
        a_la_venta = producto is not None and producto["activo"]
        precio = producto["precio_centavos"] if a_la_venta else None
        lista = oferta = None
        if a_la_venta:
            vigente = await _oferta(conn, negocio_id, sucursal_id, producto["id"])
            if vigente and (precio is None or vigente["precio_centavos"] < precio):
                oferta, lista, precio = vigente, precio, vigente["precio_centavos"]
        await conn.execute(
            "insert into escaneos (negocio_id, sucursal_id, usuario_id, ean, producto_id,"
            " precio_centavos, promocion_id, precision_m, modo)"
            " values ($1, $2, $3, $4, $5, $6, $7, $8, $9)",
            negocio_id,
            sucursal_id,
            usuario_id,
            ean,
            producto["id"] if producto else None,
            precio,
            oferta["id"] if oferta else None,
            None if precision_m is None else round(min(precision_m, _PRECISION_TOPE)),
            modo,
        )
    if not a_la_venta:
        estado = "no_encontrado"
    else:
        estado = "sin_precio" if precio is None else "ok"
    return {
        "estado": estado,
        "ean": ean,
        "nombre": producto["nombre"] if a_la_venta else None,
        "marca": producto["marca"] if a_la_venta else None,
        "imagen_url": producto["imagen_url"] if a_la_venta else None,
        "precio_centavos": precio,
        "precio_lista_centavos": lista,
        "oferta_hasta": oferta["hasta"] if oferta else None,
        "sucursal": sucursal,
    }
