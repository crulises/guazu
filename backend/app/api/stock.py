"""Stock de UNA sucursal de un negocio: saldos, ingresos, salidas, conteos y vencimientos.

`stock.ver` para mirar y `stock.ajustar` para escribir; el backend autoriza, las apps no. La
sucursal va siempre en `?sucursal_id=`. Los POST aceptan la cabecera `Idempotency-Key`: un
reenvío con la misma clave devuelve la respuesta guardada y no registra nada de nuevo. Ninguna
respuesta expone costos (eso es `stock.ver_costos`, en productos).
"""

import json
from datetime import date
from typing import Annotated, Any, Literal
from uuid import UUID

import asyncpg
from fastapi import APIRouter, Depends, Header, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.db import get_pool
from app.services import stock
from app.services.permisos import Contexto, exigir
from app.services.reglas import ReglaError
from app.tenant import tx_negocio

router = APIRouter(prefix="/negocios/{negocio_id}", tags=["stock"])

Clave = Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=200)]


class IngresoIn(BaseModel):
    producto_id: UUID
    cantidad: int
    tipo: Literal["compra", "devolucion"] = "compra"
    vence_el: date | None = None
    codigo: str | None = Field(default=None, max_length=80)
    referencia: str | None = Field(default=None, max_length=200)


class SalidaIn(BaseModel):
    producto_id: UUID
    cantidad: int
    tipo: Literal["merma", "consumo_personal", "retiro_sin_pago", "ajuste"]
    lote_id: UUID | None = None
    referencia: str | None = Field(default=None, max_length=200)


class ConteoIn(BaseModel):
    producto_id: UUID
    contada: int
    lote_id: UUID | None = None
    referencia: str | None = Field(default=None, max_length=200)


class MovimientoOut(BaseModel):
    id: UUID
    producto_id: UUID
    lote_id: UUID | None
    tipo: str
    cantidad: int
    created_at: str


class MovimientosOut(BaseModel):
    movimientos: list[MovimientoOut]


class LoteSaldoOut(BaseModel):
    lote_id: UUID | None
    vence_el: date | None
    codigo: str | None
    cantidad: int


class SaldoOut(BaseModel):
    producto_id: UUID
    ean: str
    nombre: str
    controla_vencimiento: bool
    cantidad: int
    lotes: list[LoteSaldoOut] | None = None


class VencimientoOut(BaseModel):
    producto_id: UUID
    nombre: str
    ean: str
    lote_id: UUID
    vence_el: date
    codigo: str | None
    cantidad: int
    vencido: bool


def _sucursal(ctx: Contexto) -> None:
    if ctx.sucursal_id is None:
        raise ReglaError("sucursal_invalida")


def _salida(movs: list[stock.Movimiento]) -> dict[str, Any]:
    return {"movimientos": [{**m.__dict__, "created_at": m.created_at.isoformat()} for m in movs]}


async def _con_clave(
    pool: asyncpg.Pool, ctx: Contexto, clave: str | None, operacion
) -> JSONResponse:
    """Corre `operacion(conn)` en la transacción del negocio. Con clave repetida devuelve lo
    guardado; con clave nueva guarda la respuesta en la misma transacción."""
    _sucursal(ctx)
    async with tx_negocio(pool, ctx.negocio_id) as conn:
        if clave:
            previa = await conn.fetchval(
                "select respuesta::text from stock_operaciones"
                " where negocio_id = $1 and clave = $2",
                ctx.negocio_id,
                clave,
            )
            if previa is not None:
                return JSONResponse(json.loads(previa), status_code=201)
        respuesta = jsonable_encoder(_salida(await operacion(conn)))
        if clave:
            await conn.execute(
                "insert into stock_operaciones (negocio_id, clave, respuesta)"
                " values ($1, $2, $3::jsonb)",
                ctx.negocio_id,
                clave,
                json.dumps(respuesta),
            )
    return JSONResponse(respuesta, status_code=201)


@router.get("/stock", response_model=list[SaldoOut], response_model_exclude_none=False)
async def ver_stock(
    producto_id: UUID | None = None,
    con_lotes: bool = False,
    limite: int = Query(default=500, ge=1, le=1000),
    desde: int = Query(default=0, ge=0),
    ctx: Contexto = Depends(exigir("stock.ver")),
    pool: asyncpg.Pool = Depends(get_pool),
) -> list[dict[str, Any]]:
    _sucursal(ctx)
    async with tx_negocio(pool, ctx.negocio_id) as conn:
        return await stock.saldos(
            conn,
            ctx.negocio_id,
            ctx.sucursal_id,
            producto_id=producto_id,
            con_lotes=con_lotes,
            limite=limite,
            desde=desde,
        )


@router.post("/stock/ingresos", response_model=MovimientosOut, status_code=201)
async def ingresar(
    body: IngresoIn,
    idempotency_key: Clave = None,
    ctx: Contexto = Depends(exigir("stock.ajustar")),
    pool: asyncpg.Pool = Depends(get_pool),
) -> JSONResponse:
    return await _con_clave(
        pool, ctx, idempotency_key, lambda conn: stock.ingresar(conn, ctx, **body.model_dump())
    )


@router.post("/stock/salidas", response_model=MovimientosOut, status_code=201)
async def egresar(
    body: SalidaIn,
    idempotency_key: Clave = None,
    ctx: Contexto = Depends(exigir("stock.ajustar")),
    pool: asyncpg.Pool = Depends(get_pool),
) -> JSONResponse:
    return await _con_clave(
        pool, ctx, idempotency_key, lambda conn: stock.egresar(conn, ctx, **body.model_dump())
    )


@router.post("/stock/conteos", response_model=MovimientosOut, status_code=201)
async def contar(
    body: ConteoIn,
    idempotency_key: Clave = None,
    ctx: Contexto = Depends(exigir("stock.ajustar")),
    pool: asyncpg.Pool = Depends(get_pool),
) -> JSONResponse:
    return await _con_clave(
        pool, ctx, idempotency_key, lambda conn: stock.contar(conn, ctx, **body.model_dump())
    )


@router.get("/stock/vencimientos", response_model=list[VencimientoOut])
async def ver_vencimientos(
    dias: int = Query(default=30, ge=0, le=3650),
    ctx: Contexto = Depends(exigir("stock.ver")),
    pool: asyncpg.Pool = Depends(get_pool),
) -> list[dict[str, Any]]:
    _sucursal(ctx)
    async with tx_negocio(pool, ctx.negocio_id) as conn:
        return await stock.vencimientos(conn, ctx.negocio_id, ctx.sucursal_id, dias)
