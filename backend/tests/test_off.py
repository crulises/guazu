"""Carga bajo demanda desde Open Food Facts: memoria, mapeo y cliente (sin red)."""

import asyncio
from decimal import Decimal

import asyncpg
import httpx
import pytest

from app.services.off import consultar, mapear
from tests import db


def test_off_consultas_existe_y_valida_ean():
    with pytest.raises(asyncpg.CheckViolationError):
        db.sql("insert into off_consultas (ean, encontrado) values ('abc', false)")
    db.sql("insert into off_consultas (ean, encontrado) values ('79997000001', false)")
    try:
        assert db.fetchval("select consultado_en from off_consultas where ean = '79997000001'")
    finally:
        db.sql("delete from off_consultas where ean = '79997000001'")


# ------------------------------------------------------------------ mapeo y cliente
def _prod(**campos):
    return {"status": 1, "product": campos}


@pytest.mark.parametrize(
    ("quantity", "esperado"),
    [
        ("900 ml", (Decimal(900), "ml")),
        ("0,9 L", (Decimal("0.9"), "l")),
        ("75 cl", (Decimal(750), "ml")),
        ("500 gr", (Decimal(500), "g")),
        ("1 lt", (Decimal(1), "l")),
        ("2 KG", (Decimal(2), "kg")),
        ("6 x 330 ml", (None, None)),
        ("mucho", (None, None)),
        ("1 unidad", (None, None)),
        (None, (None, None)),
    ],
)
def test_mapear_tamano(quantity, esperado):
    campos = {"product_name": "Aceite"}
    if quantity is not None:
        campos["quantity"] = quantity
    p = mapear("7790000000001", _prod(**campos))
    assert (p.tamano_valor, p.tamano_unidad) == esperado


def test_mapear_nombre_marca_e_imagen():
    p = mapear(
        "7790000000001",
        _prod(product_name="Aceite", brands="Cocinero,Molinos", image_front_url="http://i/a.jpg"),
    )
    assert (p.nombre, p.marca, p.imagen_url) == ("Aceite", "Cocinero", "http://i/a.jpg")
    assert p.ean == "7790000000001" and p.crudo["product_name"] == "Aceite"


def test_mapear_nombre_prefiere_espanol_y_cae_a_generico():
    assert mapear("1", _prod(product_name="Oil", product_name_es="Aceite")).nombre == "Aceite"
    assert mapear("1", _prod(generic_name="  Aceite comun ")).nombre == "Aceite comun"


def test_mapear_sin_producto_o_sin_nombre_es_none():
    assert mapear("1", {"status": 0}) is None
    assert mapear("1", {"status": 1, "product": {"brands": "X"}}) is None
    assert mapear("1", _prod(product_name="   ")) is None


def _cliente(handler):
    return httpx.MockTransport(handler)


def test_consultar_devuelve_json_y_manda_user_agent():
    vistos = []

    def handler(req: httpx.Request):
        vistos.append(req)
        return httpx.Response(200, json={"status": 1, "product": {"product_name": "A"}})

    r = asyncio.run(
        consultar("7790000000001", user_agent="Guazu/9", timeout=1, transport=_cliente(handler))
    )
    assert r["status"] == 1
    assert vistos[0].headers["user-agent"] == "Guazu/9"
    assert "7790000000001" in str(vistos[0].url)


def test_consultar_404_con_status_cero_se_devuelve_tal_cual():
    def handler(req):
        return httpx.Response(404, json={"status": 0})

    r = asyncio.run(consultar("1", user_agent="u", timeout=1, transport=_cliente(handler)))
    assert r == {"status": 0}


def test_consultar_ante_fallos_devuelve_none():
    def caido(req):
        return httpx.Response(500, json={})

    def red(req):
        raise httpx.ConnectError("sin red")

    def roto(req):
        return httpx.Response(200, content=b"{no es json")

    for h in (caido, red, roto):
        r = asyncio.run(consultar("1", user_agent="u", timeout=1, transport=_cliente(h)))
        assert r is None
