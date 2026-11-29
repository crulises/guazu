"""Integridad del stock en Postgres: lo que la base garantiza aunque el backend se equivoque."""

import datetime
import uuid

import asyncpg
import pytest

from tests import db


@pytest.fixture
def base(negocio):
    """Un negocio, su sucursal, un producto y un usuario sembrados por SQL."""
    negocio_id, sucursal_id = negocio()
    ean = "".join(str(uuid.uuid4().int)[:13])
    producto_id = db.fetchval(
        "insert into productos (negocio_id, ean, nombre) values ($1, $2, 'Yerba') returning id",
        negocio_id,
        ean,
    )
    usuario_id = db.fetchval(
        "insert into usuarios (auth_id, alias) values ($1, 'stock-test') returning id",
        uuid.uuid4(),
    )
    yield negocio_id, sucursal_id, producto_id, usuario_id
    db.borrar_negocio(negocio_id)
    db.borrar_usuarios([usuario_id])


def _mov(base, tipo, cantidad, lote_id=None):
    negocio_id, sucursal_id, producto_id, usuario_id = base
    return db.sql(
        """
        insert into movimientos_stock
          (negocio_id, sucursal_id, producto_id, lote_id, tipo, cantidad, usuario_id, rol)
        values ($1, $2, $3, $4, $5, $6, $7, 'dueno')
        """,
        negocio_id,
        sucursal_id,
        producto_id,
        lote_id,
        tipo,
        cantidad,
        usuario_id,
    )


def _lote(base, vence_el):
    negocio_id, sucursal_id, producto_id, _ = base
    return db.fetchval(
        """
        insert into lotes (negocio_id, sucursal_id, producto_id, vence_el)
        values ($1, $2, $3, $4) returning id
        """,
        negocio_id,
        sucursal_id,
        producto_id,
        datetime.date.fromisoformat(vence_el),
    )


def _saldos(base):
    return db.fetch("select lote_id, cantidad from stock_saldos where producto_id = $1", base[2])


def test_movimiento_actualiza_saldo(base):
    _mov(base, "compra", 5)
    _mov(base, "merma", -2)
    saldos = _saldos(base)
    assert [(s["lote_id"], s["cantidad"]) for s in saldos] == [(None, 3)]


def test_saldo_no_baja_de_cero(base):
    with pytest.raises(asyncpg.CheckViolationError) as e:
        _mov(base, "ajuste", -1)
    assert e.value.constraint_name == "stock_saldos_cantidad_check"
    cuenta = db.fetchval("select count(*) from movimientos_stock where producto_id = $1", base[2])
    assert cuenta == 0


def test_movimientos_son_append_only(base):
    _mov(base, "compra", 5)
    with pytest.raises(asyncpg.PostgresError):
        db.sql("update movimientos_stock set referencia = 'x' where producto_id = $1", base[2])
    with pytest.raises(asyncpg.PostgresError):
        db.sql("delete from movimientos_stock where producto_id = $1", base[2])


@pytest.mark.parametrize(
    ("tipo", "cantidad"),
    [
        ("merma", 3),
        ("consumo_personal", 3),
        ("retiro_sin_pago", 3),
        ("compra", -3),
        ("devolucion", -3),
        ("ajuste", 0),
        ("compra", 0),
    ],
)
def test_tipo_y_signo_coherentes(base, tipo, cantidad):
    _mov(base, "compra", 10) if cantidad < 0 else None
    with pytest.raises(asyncpg.CheckViolationError):
        _mov(base, tipo, cantidad)


def test_saldo_sin_lote_y_con_lote_son_filas_distintas(base):
    lote = _lote(base, "2027-01-31")
    _mov(base, "compra", 4)
    _mov(base, "compra", 6, lote)
    _mov(base, "compra", 1, lote)
    saldos = {s["lote_id"]: s["cantidad"] for s in _saldos(base)}
    assert saldos == {None: 4, lote: 7}


def test_lote_unico_por_vencimiento(base):
    _lote(base, "2027-01-31")
    with pytest.raises(asyncpg.UniqueViolationError) as e:
        _lote(base, "2027-01-31")
    assert e.value.constraint_name == "lotes_vencimiento_idx"
    _lote(base, "2027-02-28")


def test_producto_controla_vencimiento_por_defecto_falso(base):
    assert db.fetchval("select controla_vencimiento from productos where id = $1", base[2]) is False
