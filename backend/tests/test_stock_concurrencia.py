"""Salidas de stock simultáneas contra la API y la base reales.

El servicio serializa las salidas de un producto con un candado de aviso: sin él, dos salidas
leerían el mismo saldo y el check de la base cortaría a una con un error en vez de un rechazo
limpio (o un reparto FEFO partido). Con él, el resultado es siempre el mismo.
"""

from concurrent.futures import ThreadPoolExecutor

import pytest

from tests import db
from tests.test_stock import Local, _codigo, en


@pytest.fixture
def local(negocio, persona):
    return Local(negocio, persona)


def _en_paralelo(local, producto, n, **kw):
    """Lanza `n` salidas de 1 unidad a la vez (una barrera no hace falta: el pool las solapa)."""
    with ThreadPoolExecutor(max_workers=n) as pool:
        futuros = [pool.submit(local.sacar, producto, 1, **kw) for _ in range(n)]
        return [f.result() for f in futuros]


def _suma_movimientos(producto):
    return db.fetchval(
        "select coalesce(sum(cantidad), 0) from movimientos_stock where producto_id = $1::uuid",
        producto,
    )


def test_salidas_simultaneas_no_dejan_stock_negativo(local):
    p = local.producto()
    assert local.ingresar(p, 10).status_code == 201
    respuestas = _en_paralelo(local, p, 20)
    exitos = [r for r in respuestas if r.status_code == 201]
    rechazos = [r for r in respuestas if r.status_code != 201]
    assert len(exitos) == 10, [r.text for r in rechazos]
    assert len(rechazos) == 10
    assert {_codigo(r) for r in rechazos} == {"stock_insuficiente"}
    assert local.saldo(p) is None or local.saldo(p)["cantidad"] == 0
    assert _suma_movimientos(p) == 0


def test_salidas_fefo_simultaneas(local):
    p = local.producto(vence=True)
    assert local.ingresar(p, 5, vence_el=en(10)).status_code == 201
    assert local.ingresar(p, 5, vence_el=en(20)).status_code == 201
    respuestas = _en_paralelo(local, p, 10)
    assert [r.status_code for r in respuestas] == [201] * 10, [r.text for r in respuestas]
    saldos = db.fetch("select cantidad from stock_saldos where producto_id = $1::uuid", p)
    assert all(s["cantidad"] == 0 for s in saldos)
    assert _suma_movimientos(p) == 0
    # Ninguna salida quedó partida entre lotes: cada una movió exactamente 1 unidad.
    assert (
        db.fetchval(
            "select count(*) from movimientos_stock where producto_id = $1::uuid and cantidad = -1",
            p,
        )
        == 10
    )
    # Y no sobró un tercer lote ni un saldo negativo.
    assert (
        db.fetchval(
            "select count(*) from stock_saldos where producto_id = $1::uuid and cantidad < 0", p
        )
        == 0
    )
