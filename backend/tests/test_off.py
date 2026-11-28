"""Carga bajo demanda desde Open Food Facts: memoria, mapeo y cliente (sin red)."""

import asyncio
from decimal import Decimal

import asyncpg
import httpx
import pytest

from app.config import get_settings
from app.services.off import consultar, mapear, traer
from app.services.ratelimit import limitador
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


# ------------------------------------------------------------------ traer


@pytest.fixture
def limpio():
    def borrar():
        db.sql("delete from off_consultas where ean like '79997%'")
        db.sql("delete from producto_fuentes where ean like '79997%'")
        db.sql("delete from catalogo_global where ean like '79997%'")

    borrar()
    limitador.reiniciar()
    yield
    borrar()
    db.quitar_config("off_consultas_por_minuto")
    limitador.reiniciar()


def _traer(eans, transport):
    """Corre `traer` para cada EAN (en paralelo) con un pool propio."""

    async def run():
        pool = await asyncpg.create_pool(get_settings().database_url, min_size=1, max_size=5)
        try:
            return await asyncio.gather(*(traer(pool, e, transport=transport) for e in eans))
        finally:
            await pool.close()

    return db.correr(run())


def _transporte(respuesta):
    pedidos = []

    def handler(req: httpx.Request):
        pedidos.append(req)
        return respuesta(req)

    return httpx.MockTransport(handler), pedidos


def _ok(req):
    return httpx.Response(
        200,
        json={
            "status": 1,
            "product": {
                "product_name": "Aceite girasol",
                "brands": "Cocinero",
                "quantity": "900 ml",
            },
        },
    )


def test_traer_guarda_en_catalogo_con_calidad_y_crudo(limpio):
    t, pedidos = _transporte(_ok)
    (fila,) = _traer(["79997000010"], t)
    assert fila["nombre"] == "Aceite girasol" and fila["origen"] == "off"
    assert fila["marca"] == "Cocinero" and fila["tamano_unidad"] == "ml"
    assert db.fetchval("select estado_calidad from catalogo_global where ean = '79997000010'")
    crudo = db.fetchval(
        "select datos->>'product_name' from producto_fuentes "
        "where ean = '79997000010' and fuente = 'off'"
    )
    assert crudo == "Aceite girasol"
    assert db.fetchval("select encontrado from off_consultas where ean = '79997000010'") is True
    assert len(pedidos) == 1


def test_traer_dos_veces_consulta_una_sola_vez(limpio):
    t, pedidos = _transporte(_ok)
    (a,) = _traer(["79997000011"], t)
    (b,) = _traer(["79997000011"], t)
    assert a["id"] == b["id"] and len(pedidos) == 1


def test_traer_no_encontrado_se_recuerda(limpio):
    t, pedidos = _transporte(lambda r: httpx.Response(404, json={"status": 0}))
    assert _traer(["79997000012"], t) == [None]
    assert db.fetchval("select encontrado from off_consultas where ean = '79997000012'") is False
    assert _traer(["79997000012"], t) == [None]
    assert len(pedidos) == 1


def test_traer_error_transitorio_no_se_recuerda(limpio):
    t, pedidos = _transporte(lambda r: httpx.Response(500, json={}))
    assert _traer(["79997000013"], t) == [None]
    assert db.fetchval("select count(*) from off_consultas where ean = '79997000013'") == 0
    assert len(pedidos) == 1


def test_traer_respeta_el_tope_por_minuto(limpio):
    db.poner_config("off_consultas_por_minuto", "1")
    t, pedidos = _transporte(_ok)
    assert _traer(["79997000014"], t)[0] is not None
    assert _traer(["79997000015"], t) == [None]
    assert len(pedidos) == 1
    assert db.fetchval("select count(*) from off_consultas where ean = '79997000015'") == 0


def test_traer_concurrente_no_rompe_y_deja_una_fila(limpio):
    t, _ = _transporte(_ok)
    filas = _traer(["79997000016", "79997000016"], t)
    assert all(f is not None for f in filas)
    assert db.fetchval("select count(*) from catalogo_global where ean = '79997000016'") == 1
