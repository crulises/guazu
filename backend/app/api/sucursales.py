"""Sucursales de UN negocio y su ubicación (punto en latitud y longitud).

`negocio.ver` para mirarlas y `sucursales.gestionar` para escribir. Una sucursal está completa
(y se le puede ofrecer al cliente) cuando está activa, tiene nombre y tiene ubicación. No se
borran: se desactivan.
"""

from typing import Any
from uuid import UUID

import asyncpg
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.db import get_pool
from app.services import auditoria
from app.services.permisos import Contexto, alcance, exigir
from app.services.reglas import ReglaError
from app.tenant import tx_negocio

router = APIRouter(prefix="/negocios/{negocio_id}/sucursales", tags=["sucursales"])


class SucursalIn(BaseModel):
    """`lat` y `lng` son obligatorias en el alta; se declaran opcionales para responder con la
    regla de ubicación."""

    nombre: str = Field(default="", max_length=120)
    lat: float | None = None
    lng: float | None = None
    direccion: str | None = Field(default=None, max_length=200)
    activa: bool = True


class SucursalPatch(BaseModel):
    nombre: str | None = Field(default=None, max_length=120)
    lat: float | None = None
    lng: float | None = None
    direccion: str | None = Field(default=None, max_length=200)
    activa: bool | None = None


class SucursalOut(BaseModel):
    id: UUID
    nombre: str
    lat: float | None
    lng: float | None
    direccion: str | None
    activa: bool
    completa: bool


_SUCURSALES = """
    select id, nombre, st_y(ubicacion::geometry) as lat, st_x(ubicacion::geometry) as lng,
           direccion, activa,
           activa and ubicacion is not null and length(btrim(nombre)) > 0 as completa
    from sucursales where negocio_id = $1
"""

# Latitud y longitud van siempre en los parámetros $3 y $4.
_PUNTO = "st_setsrid(st_makepoint($4, $3), 4326)::geography"


def _validar_ubicacion(lat: float | None, lng: float | None) -> None:
    # `not (a <= x <= b)` también rechaza NaN
    if lat is None or lng is None or not (-90 <= lat <= 90 and -180 <= lng <= 180):
        raise ReglaError("sucursal_ubicacion_invalida")


def _direccion(valor: str | None) -> str | None:
    return (valor or "").strip() or None


async def _ficha(conn: asyncpg.Connection, negocio_id: UUID, sucursal_id: UUID) -> dict[str, Any]:
    fila = await conn.fetchrow(_SUCURSALES + " and id = $2", negocio_id, sucursal_id)
    if fila is None:
        raise ReglaError("sucursal_invalida")
    return dict(fila)


@router.get("", response_model=list[SucursalOut])
async def listar(
    ctx: Contexto = Depends(exigir("negocio.ver")), pool: asyncpg.Pool = Depends(get_pool)
) -> list[dict[str, Any]]:
    async with tx_negocio(pool, ctx.negocio_id) as conn:
        filas = await conn.fetch(_SUCURSALES + " order by lower(nombre), id", ctx.negocio_id)
    return [dict(f) for f in filas]


@router.post("", response_model=SucursalOut, status_code=201)
async def crear(
    body: SucursalIn,
    ctx: Contexto = Depends(exigir("sucursales.gestionar")),
    pool: asyncpg.Pool = Depends(get_pool),
) -> dict[str, Any]:
    # Un rol acotado a una sucursal no crea sucursales
    if None not in await alcance(pool, ctx.usuario.id, ctx.negocio_id, "sucursales.gestionar"):
        raise ReglaError("sin_permiso")
    _validar_ubicacion(body.lat, body.lng)
    async with tx_negocio(pool, ctx.negocio_id) as conn:
        sucursal_id = await conn.fetchval(
            "insert into sucursales (negocio_id, nombre, ubicacion, direccion, activa)"  # noqa: S608
            f" values ($1, $2, {_PUNTO}, $5, $6) returning id",
            ctx.negocio_id,
            body.nombre.strip(),
            body.lat,
            body.lng,
            _direccion(body.direccion),
            body.activa,
        )
        ficha = await _ficha(conn, ctx.negocio_id, sucursal_id)
        await auditoria.registrar(
            conn,
            usuario_id=ctx.usuario.id,
            rol=ctx.rol,
            accion="sucursal.crear",
            entidad="sucursal",
            entidad_id=sucursal_id,
            negocio_id=ctx.negocio_id,
            sucursal_id=sucursal_id,
            despues={k: v for k, v in ficha.items() if k not in ("id", "completa")},
        )
    return ficha


@router.patch("/{sucursal_id}", response_model=SucursalOut)
async def editar(
    sucursal_id: UUID,
    body: SucursalPatch,
    # `exigir` toma `sucursal_id` del path: valida que sea del negocio y acota el permiso
    ctx: Contexto = Depends(exigir("sucursales.gestionar")),
    pool: asyncpg.Pool = Depends(get_pool),
) -> dict[str, Any]:
    cambios: dict[str, Any] = {k: getattr(body, k) for k in body.model_fields_set}
    if "lat" in cambios or "lng" in cambios:
        _validar_ubicacion(cambios.get("lat"), cambios.get("lng"))
    for obligatorio in ("nombre", "activa"):
        if obligatorio in cambios and cambios[obligatorio] is None:
            del cambios[obligatorio]
    if "nombre" in cambios:
        cambios["nombre"] = cambios["nombre"].strip()
    if "direccion" in cambios:
        cambios["direccion"] = _direccion(cambios["direccion"])
    async with tx_negocio(pool, ctx.negocio_id) as conn:
        await conn.execute(
            "select 1 from sucursales where id = $1 and negocio_id = $2 for update",
            sucursal_id,
            ctx.negocio_id,
        )
        antes = await _ficha(conn, ctx.negocio_id, sucursal_id)
        reales = {k: v for k, v in cambios.items() if antes[k] != v}
        if not reales:
            return antes
        sets: list[str] = []
        args: list[Any] = [sucursal_id, ctx.negocio_id]
        if "lat" in reales or "lng" in reales:
            reales = {**reales, "lat": cambios["lat"], "lng": cambios["lng"]}
            args += [cambios["lat"], cambios["lng"]]
            sets.append(f"ubicacion = {_PUNTO}")
        for columna in ("nombre", "direccion", "activa"):
            if columna in reales:
                args.append(reales[columna])
                sets.append(f"{columna} = ${len(args)}")
        await conn.execute(
            f"update sucursales set {', '.join(sets)} where id = $1 and negocio_id = $2",  # noqa: S608
            *args,
        )
        await auditoria.registrar(
            conn,
            usuario_id=ctx.usuario.id,
            rol=ctx.rol,
            accion="sucursal.editar",
            entidad="sucursal",
            entidad_id=sucursal_id,
            negocio_id=ctx.negocio_id,
            sucursal_id=sucursal_id,
            antes={k: antes[k] for k in reales},
            despues=reales,
        )
        return await _ficha(conn, ctx.negocio_id, sucursal_id)
