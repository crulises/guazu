"""Ofertas de UN negocio: precio promocional de un producto en una o varias sucursales.

`productos.ver` para mirarlas y `precios.editar` para darlas de alta o de baja, en cada sucursal
que se toca. Cada sucursal tiene su fila; las creadas juntas comparten `grupo_id` y entran todas
o ninguna. No se editan: se dan de baja y se cargan de nuevo. Las fechas llevan zona horaria; el
período incluye `desde` y excluye `hasta`.
"""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import asyncpg
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from app.db import get_pool
from app.services import auditoria, productos
from app.services.permisos import Contexto, alcance, exigir
from app.services.reglas import ReglaError
from app.tenant import tx_negocio

router = APIRouter(prefix="/negocios/{negocio_id}/promociones", tags=["promociones"])


class PromocionIn(BaseModel):
    """Las sucursales se indican con `sucursal_ids` o con `todas` (las que existen ahora; una
    creada después no hereda la oferta). Sin `desde`, empieza ahora; sin `hasta`, no vence."""

    producto_id: UUID
    precio_centavos: int = Field(gt=0, le=100_000_000_000)
    desde: datetime | None = None
    hasta: datetime | None = None
    sucursal_ids: list[UUID] | None = Field(default=None, max_length=500)
    todas: bool = False


class PromocionOut(BaseModel):
    id: UUID
    grupo_id: UUID
    sucursal_id: UUID
    producto_id: UUID
    precio_centavos: int
    desde: datetime
    hasta: datetime | None
    vigente: bool


_COLUMNAS = """
    id, grupo_id, sucursal_id, producto_id, precio_centavos, desde, hasta,
    desde <= now() and (hasta is null or now() < hasta) as vigente
"""
_DATOS = ("grupo_id", "producto_id", "precio_centavos", "desde", "hasta")


def _fecha(valor: datetime | None) -> datetime | None:
    """En UTC. Sin zona horaria no se sabe a qué momento se refiere."""
    if valor is None:
        return None
    if valor.utcoffset() is not None:
        try:
            return valor.astimezone(UTC)
        except OverflowError:
            pass
    raise ReglaError(
        "promocion_fechas_invalidas",
        detalle="Las fechas van con zona horaria, por ejemplo 2026-12-05T10:00:00-03:00.",
    )


def _exigir_en(permitidas: frozenset[UUID | None], sucursales: list[UUID]) -> None:
    if None not in permitidas and not permitidas.issuperset(sucursales):
        raise ReglaError("sin_permiso")


async def _destinos(conn: asyncpg.Connection, negocio_id: UUID, body: PromocionIn) -> list[UUID]:
    """Las sucursales de la oferta, sin repetir y en orden fijo: dos altas simultáneas se
    esperan en vez de bloquearse entre sí."""
    filas = await conn.fetch("select id from sucursales where negocio_id = $1", negocio_id)
    propias = {f["id"] for f in filas}
    pedidas = propias if body.todas else set(body.sucursal_ids or [])
    if not pedidas:
        raise ReglaError("promocion_sin_sucursales")
    if not pedidas <= propias:
        raise ReglaError("sucursal_invalida")
    return sorted(pedidas)


@router.post("", response_model=list[PromocionOut], status_code=201)
async def crear(
    body: PromocionIn,
    ctx: Contexto = Depends(exigir("precios.editar")),
    pool: asyncpg.Pool = Depends(get_pool),
) -> list[dict[str, Any]]:
    if body.todas and body.sucursal_ids:
        raise ReglaError("dato_invalido", detalle="Indicá `sucursal_ids` o `todas`, no los dos.")
    desde, hasta = _fecha(body.desde), _fecha(body.hasta)
    permitidas = await alcance(pool, ctx.usuario.id, ctx.negocio_id, "precios.editar")
    grupo_id = uuid4()
    creadas = []
    # Una sola transacción: si una sucursal falla, no queda ninguna
    async with tx_negocio(pool, ctx.negocio_id) as conn:
        await productos.producto_o_404(conn, ctx.negocio_id, body.producto_id)
        destinos = await _destinos(conn, ctx.negocio_id, body)
        _exigir_en(permitidas, destinos)
        for sucursal_id in destinos:
            fila = await conn.fetchrow(
                "insert into promociones (negocio_id, sucursal_id, producto_id, grupo_id,"  # noqa: S608
                " precio_centavos, desde, hasta, creado_por)"
                " values ($1, $2, $3, $4, $5, coalesce($6, now()), $7, $8)"
                f" returning {_COLUMNAS}",
                ctx.negocio_id,
                sucursal_id,
                body.producto_id,
                grupo_id,
                body.precio_centavos,
                desde,
                hasta,
                ctx.usuario.id,
            )
            await auditoria.registrar(
                conn,
                usuario_id=ctx.usuario.id,
                rol=ctx.rol,
                accion="promocion.crear",
                entidad="promocion",
                entidad_id=fila["id"],
                negocio_id=ctx.negocio_id,
                sucursal_id=sucursal_id,
                despues={k: fila[k] for k in _DATOS},
            )
            creadas.append(dict(fila))
    return creadas


@router.get("", response_model=list[PromocionOut])
async def listar(
    producto_id: UUID | None = None,
    vigentes: bool = False,
    limite: int = Query(default=500, ge=1, le=1000),
    desde: int = Query(default=0, ge=0),
    ctx: Contexto = Depends(exigir("productos.ver")),
    pool: asyncpg.Pool = Depends(get_pool),
) -> list[dict[str, Any]]:
    filtros, args = "", [ctx.negocio_id]
    if producto_id:
        args.append(producto_id)
        filtros += f" and producto_id = ${len(args)}"
    if vigentes:
        filtros += " and desde <= now() and (hasta is null or now() < hasta)"
    args += [limite, desde]
    async with tx_negocio(pool, ctx.negocio_id) as conn:
        if producto_id:
            await productos.producto_o_404(conn, ctx.negocio_id, producto_id)
        filas = await conn.fetch(
            f"select {_COLUMNAS} from promociones where negocio_id = $1{filtros}"  # noqa: S608
            f" order by promociones.desde desc, id limit ${len(args) - 1} offset ${len(args)}",
            *args,
        )
    return [dict(f) for f in filas]


@router.delete("/{promocion_id}", status_code=204)
async def borrar(
    promocion_id: UUID,
    ctx: Contexto = Depends(exigir("precios.editar")),
    pool: asyncpg.Pool = Depends(get_pool),
) -> None:
    """Da de baja la oferta en UNA sucursal; las demás del grupo siguen."""
    permitidas = await alcance(pool, ctx.usuario.id, ctx.negocio_id, "precios.editar")
    async with tx_negocio(pool, ctx.negocio_id) as conn:
        fila = await conn.fetchrow(
            f"delete from promociones where id = $1 and negocio_id = $2 returning {_COLUMNAS}",  # noqa: S608
            promocion_id,
            ctx.negocio_id,
        )
        if fila is None:
            raise ReglaError("promocion_inexistente")
        # Sin permiso en esa sucursal, el error deshace el borrado
        _exigir_en(permitidas, [fila["sucursal_id"]])
        await auditoria.registrar(
            conn,
            usuario_id=ctx.usuario.id,
            rol=ctx.rol,
            accion="promocion.borrar",
            entidad="promocion",
            entidad_id=promocion_id,
            negocio_id=ctx.negocio_id,
            sucursal_id=fila["sucursal_id"],
            antes={k: fila[k] for k in _DATOS},
        )
