"""Stock: ingresos, salidas FEFO, conteos y vencimientos (hito #9).

El saldo de cada producto, sucursal y lote lo mantiene un trigger en Postgres a partir del libro
de movimientos, y un check impide que baje de cero. Acá viven las reglas que la base no sabe:
el tope por movimiento, el vencimiento obligatorio, el reparto FEFO y la regla de que una
salida que no alcanza se rechaza entera. Todo corre en la transacción de un negocio.
"""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from uuid import UUID

import asyncpg

from app.services import auditoria, config
from app.services.permisos import Contexto
from app.services.reglas import ReglaError

TIPOS_INGRESO = ("compra", "devolucion")
TIPOS_SALIDA = ("merma", "consumo_personal", "retiro_sin_pago", "ajuste")


@dataclass
class Movimiento:
    id: UUID
    producto_id: UUID
    lote_id: UUID | None
    tipo: str
    cantidad: int
    created_at: datetime


async def _validar_cantidad(conn: asyncpg.Connection, ctx: Contexto, cantidad: int) -> None:
    if cantidad <= 0:
        raise ReglaError("stock_cantidad_invalida")
    tope = await config.leer(conn, "stock_tope_movimiento", ctx.negocio_id)
    if cantidad > tope:
        raise ReglaError("stock_sobre_tope", tope=tope)


async def _producto(conn: asyncpg.Connection, ctx: Contexto, producto_id: UUID) -> asyncpg.Record:
    fila = await conn.fetchrow(
        "select id, controla_vencimiento from productos where id = $1 and negocio_id = $2",
        producto_id,
        ctx.negocio_id,
    )
    if fila is None:
        raise ReglaError("stock_producto_inexistente")
    return fila


async def _lote_propio(
    conn: asyncpg.Connection, ctx: Contexto, producto_id: UUID, lote_id: UUID
) -> None:
    """El lote tiene que ser de este producto, negocio y sucursal; si no, no existe."""
    if not await conn.fetchval(
        "select true from lotes where id = $1 and negocio_id = $2 and sucursal_id = $3"
        " and producto_id = $4",
        lote_id,
        ctx.negocio_id,
        ctx.sucursal_id,
        producto_id,
    ):
        raise ReglaError("stock_lote_inexistente")


async def _bloquear(conn: asyncpg.Connection, ctx: Contexto, producto_id: UUID) -> None:
    """Serializa las salidas y los conteos de un mismo producto y sucursal hasta el commit.

    `guazu_app` no puede escribir `stock_saldos` (solo el trigger), así que tampoco `for update`
    sobre ella: se usa un candado de aviso por clave. En READ COMMITTED lo que se lee después
    de obtenerlo ya incluye lo que confirmó quien lo tenía antes."""
    await conn.execute(
        "select pg_advisory_xact_lock(hashtextextended($1, 0))",
        f"stock:{ctx.negocio_id}:{ctx.sucursal_id}:{producto_id}",
    )


async def _insertar(
    conn: asyncpg.Connection,
    ctx: Contexto,
    producto_id: UUID,
    lote_id: UUID | None,
    tipo: str,
    cantidad: int,
    referencia: str | None,
) -> Movimiento:
    fila = await conn.fetchrow(
        """
        insert into movimientos_stock (negocio_id, sucursal_id, producto_id, lote_id, tipo,
                                       cantidad, referencia, usuario_id, rol)
        values ($1, $2, $3, $4, $5, $6, $7, $8, $9)
        returning id, producto_id, lote_id, tipo, cantidad, created_at
        """,
        ctx.negocio_id,
        ctx.sucursal_id,
        producto_id,
        lote_id,
        tipo,
        cantidad,
        referencia,
        ctx.usuario.id,
        ctx.rol,
    )
    return Movimiento(**dict(fila))


async def _auditar(
    conn: asyncpg.Connection, ctx: Contexto, producto_id: UUID, tipo: str, movs: list[Movimiento]
) -> None:
    await auditoria.registrar(
        conn,
        usuario_id=ctx.usuario.id,
        rol=ctx.rol,
        accion=f"stock.{tipo}",
        entidad="stock",
        entidad_id=producto_id,
        negocio_id=ctx.negocio_id,
        sucursal_id=ctx.sucursal_id,
        despues={
            "movimientos": [{"lote_id": m.lote_id, "cantidad": m.cantidad} for m in movs],
        },
    )


async def ingresar(
    conn: asyncpg.Connection,
    ctx: Contexto,
    *,
    producto_id: UUID,
    cantidad: int,
    tipo: str,
    vence_el: date | None = None,
    codigo: str | None = None,
    referencia: str | None = None,
) -> list[Movimiento]:
    await _validar_cantidad(conn, ctx, cantidad)
    producto = await _producto(conn, ctx, producto_id)
    lote_id = None
    if producto["controla_vencimiento"]:
        if vence_el is None:
            raise ReglaError("stock_requiere_vencimiento")
        # La fecha manda: misma fecha, mismo lote; el codigo del primero se conserva.
        lote_id = await conn.fetchval(
            """
            insert into lotes (negocio_id, sucursal_id, producto_id, vence_el, codigo)
            values ($1, $2, $3, $4, $5)
            on conflict (negocio_id, sucursal_id, producto_id, vence_el)
            do update set codigo = coalesce(lotes.codigo, excluded.codigo)
            returning id
            """,
            ctx.negocio_id,
            ctx.sucursal_id,
            producto_id,
            vence_el,
            codigo,
        )
    elif vence_el is not None:
        raise ReglaError("stock_vencimiento_no_aplica")
    mov = await _insertar(conn, ctx, producto_id, lote_id, tipo, cantidad, referencia)
    await _auditar(conn, ctx, producto_id, tipo, [mov])
    return [mov]


async def egresar(
    conn: asyncpg.Connection,
    ctx: Contexto,
    *,
    producto_id: UUID,
    cantidad: int,
    tipo: str,
    lote_id: UUID | None = None,
    referencia: str | None = None,
) -> list[Movimiento]:
    """Salida de un lote, o FEFO si no se indica: los que vencen antes primero y el saldo sin
    lote (sin vencimiento) al final. Si no alcanza, no sale nada."""
    await _validar_cantidad(conn, ctx, cantidad)
    await _producto(conn, ctx, producto_id)
    await _bloquear(conn, ctx, producto_id)
    if lote_id is not None:
        await _lote_propio(conn, ctx, producto_id, lote_id)
        partes = [(lote_id, cantidad)]
    else:
        # Con el candado tomado, dos salidas del mismo producto se turnan: la segunda ve lo
        # que dejó la primera. El check del saldo sigue siendo la última barrera.
        filas = await conn.fetch(
            """
            select s.lote_id, s.cantidad
            from stock_saldos s
            left join lotes l on l.id = s.lote_id and l.negocio_id = s.negocio_id
            where s.negocio_id = $1 and s.sucursal_id = $2 and s.producto_id = $3
              and s.cantidad > 0
            order by l.vence_el asc nulls last, s.lote_id
            """,
            ctx.negocio_id,
            ctx.sucursal_id,
            producto_id,
        )
        partes, falta = [], cantidad
        for f in filas:
            if falta == 0:
                break
            tomar = min(falta, f["cantidad"])
            partes.append((f["lote_id"], tomar))
            falta -= tomar
        if falta:
            raise ReglaError("stock_insuficiente")
    movs = [
        await _insertar(conn, ctx, producto_id, lote, tipo, -parte, referencia)
        for lote, parte in partes
    ]
    await _auditar(conn, ctx, producto_id, tipo, movs)
    return movs


async def contar(
    conn: asyncpg.Connection,
    ctx: Contexto,
    *,
    producto_id: UUID,
    contada: int,
    lote_id: UUID | None = None,
    referencia: str | None = None,
) -> list[Movimiento]:
    """Registra un `ajuste` por la diferencia entre lo contado y el saldo del momento, del lote
    indicado o del saldo sin lote. Si coinciden no se registra nada."""
    if contada < 0:
        raise ReglaError("stock_cantidad_invalida")
    tope = await config.leer(conn, "stock_tope_movimiento", ctx.negocio_id)
    if contada > tope:
        raise ReglaError("stock_sobre_tope", tope=tope)
    await _producto(conn, ctx, producto_id)
    await _bloquear(conn, ctx, producto_id)
    if lote_id is not None:
        await _lote_propio(conn, ctx, producto_id, lote_id)
    actual = await conn.fetchval(
        """
        select cantidad from stock_saldos
        where negocio_id = $1 and sucursal_id = $2 and producto_id = $3
          and lote_id is not distinct from $4
        """,
        ctx.negocio_id,
        ctx.sucursal_id,
        producto_id,
        lote_id,
    )
    diferencia = contada - (actual or 0)
    if diferencia == 0:
        return []
    mov = await _insertar(conn, ctx, producto_id, lote_id, "ajuste", diferencia, referencia)
    await _auditar(conn, ctx, producto_id, "ajuste", [mov])
    return [mov]


async def saldos(
    conn: asyncpg.Connection,
    negocio_id: UUID,
    sucursal_id: UUID,
    *,
    producto_id: UUID | None = None,
    con_lotes: bool = False,
    limite: int = 500,
    desde: int = 0,
) -> list[dict[str, Any]]:
    """Saldo por producto (con saldo registrado) y, si se pide, desglosado por lote."""
    filas = await conn.fetch(
        """
        select p.id as producto_id, p.ean, p.nombre, p.controla_vencimiento,
               sum(s.cantidad)::bigint as cantidad
        from stock_saldos s
        join productos p on p.id = s.producto_id and p.negocio_id = s.negocio_id
        where s.negocio_id = $1 and s.sucursal_id = $2 and ($3::uuid is null or p.id = $3)
        group by p.id
        order by lower(p.nombre), p.id
        limit $4 offset $5
        """,
        negocio_id,
        sucursal_id,
        producto_id,
        limite,
        desde,
    )
    salida = [dict(f) for f in filas]
    if con_lotes and salida:
        detalle = await conn.fetch(
            """
            select s.producto_id, s.lote_id, l.vence_el, l.codigo, s.cantidad
            from stock_saldos s
            left join lotes l on l.id = s.lote_id and l.negocio_id = s.negocio_id
            where s.negocio_id = $1 and s.sucursal_id = $2 and s.producto_id = any($3)
              and s.cantidad > 0
            order by l.vence_el nulls last, s.lote_id
            """,
            negocio_id,
            sucursal_id,
            [f["producto_id"] for f in salida],
        )
        for f in salida:
            f["lotes"] = [
                {k: d[k] for k in ("lote_id", "vence_el", "codigo", "cantidad")}
                for d in detalle
                if d["producto_id"] == f["producto_id"]
            ]
    return salida


async def vencimientos(
    conn: asyncpg.Connection, negocio_id: UUID, sucursal_id: UUID, dias: int
) -> list[dict[str, Any]]:
    """Lotes con saldo que vencen dentro de `dias` días o ya vencieron, los más urgentes antes."""
    filas = await conn.fetch(
        """
        select p.id as producto_id, p.nombre, p.ean, l.id as lote_id, l.vence_el, l.codigo,
               s.cantidad,
               l.vence_el < (now() at time zone 'America/Argentina/Buenos_Aires')::date as vencido
        from stock_saldos s
        join lotes l on l.id = s.lote_id and l.negocio_id = s.negocio_id
        join productos p on p.id = s.producto_id and p.negocio_id = s.negocio_id
        where s.negocio_id = $1 and s.sucursal_id = $2 and s.cantidad > 0
          and l.vence_el <= (now() at time zone 'America/Argentina/Buenos_Aires')::date + $3::int
        order by l.vence_el, lower(p.nombre), l.id
        """,
        negocio_id,
        sucursal_id,
        dias,
    )
    return [dict(f) for f in filas]
