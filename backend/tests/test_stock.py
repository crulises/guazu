"""Stock contra la API y la base reales: ingresos, salidas FEFO, conteos y vencimientos."""

import datetime
import itertools

import pytest

from tests import db

_secuencia = itertools.count(1)
HOY = datetime.date.today()


def _dv(base: str) -> str:
    suma = sum(int(c) * (3 if i % 2 == 0 else 1) for i, c in enumerate(reversed(base)))
    return base + str((10 - suma % 10) % 10)


def nuevo_ean() -> str:
    return _dv(f"79997{next(_secuencia) + 1000:07d}")


def en(dias: int) -> str:
    return (HOY + datetime.timedelta(days=dias)).isoformat()


class Local:
    """Un negocio con su dueño y un cajero (el cajero ve el stock pero no lo ajusta)."""

    def __init__(self, negocio, persona):
        self.id, self.sucursal = negocio()
        self.dueno, self.cajero = persona(), persona()
        db.dar_rol(self.dueno.id, self.id, "dueno")
        db.dar_rol(self.cajero.id, self.id, "cajero")
        self.base = f"/v1/negocios/{self.id}"

    def q(self, ruta, sucursal=None):
        return f"{self.base}{ruta}?sucursal_id={sucursal or self.sucursal}"

    def post_clave(self, ruta, cuerpo, clave):
        """POST del dueño con la cabecera de idempotencia."""
        d = self.dueno
        return d.client.post(
            self.q(ruta), json=cuerpo, headers={**d.headers, "Idempotency-Key": clave}
        )

    def producto(self, vence=False, nombre="Leche"):
        r = self.dueno.post(
            f"{self.base}/productos",
            json={"ean": nuevo_ean(), "nombre": nombre, "controla_vencimiento": vence},
        )
        assert r.status_code == 201, r.text
        return r.json()["id"]

    def ingresar(self, producto, cantidad, quien=None, **kw):
        cuerpo = {"producto_id": producto, "cantidad": cantidad, "tipo": "compra", **kw}
        return (quien or self.dueno).post(self.q("/stock/ingresos"), json=cuerpo)

    def sacar(self, producto, cantidad, tipo="merma", **kw):
        cuerpo = {"producto_id": producto, "cantidad": cantidad, "tipo": tipo, **kw}
        return self.dueno.post(self.q("/stock/salidas"), json=cuerpo)

    def contar(self, producto, contada, **kw):
        cuerpo = {"producto_id": producto, "contada": contada, **kw}
        return self.dueno.post(self.q("/stock/conteos"), json=cuerpo)

    def saldo(self, producto, lotes=False):
        extra = f"&producto_id={producto}" + ("&con_lotes=true" if lotes else "")
        r = self.dueno.get(self.q("/stock") + extra)
        assert r.status_code == 200, r.text
        filas = r.json()
        return filas[0] if filas else None


@pytest.fixture
def local(negocio, persona):
    return Local(negocio, persona)


def _codigo(r):
    return r.json()["detail"]["codigo"]


def _cuenta(producto):
    return db.fetchval(
        "select count(*) from movimientos_stock where producto_id = $1::uuid", producto
    )


def _lote(local, producto, vence):
    return db.fetchval(
        "select id::text from lotes where producto_id = $1::uuid and vence_el = $2", producto, vence
    )


# ------------------------------------------------------------------------------- ingresos


def test_ingreso_sin_lote_suma_saldo(local):
    p = local.producto()
    r = local.ingresar(p, 10)
    assert r.status_code == 201, r.text
    mov = r.json()["movimientos"]
    assert [(m["tipo"], m["cantidad"], m["lote_id"]) for m in mov] == [("compra", 10, None)]
    assert local.ingresar(p, 5, tipo="devolucion").status_code == 201
    assert local.saldo(p)["cantidad"] == 15


def test_ingreso_con_lote_crea_y_reutiliza_lote(local):
    p = local.producto(vence=True)
    a = local.ingresar(p, 4, vence_el=en(10), codigo="L1").json()["movimientos"][0]
    b = local.ingresar(p, 6, vence_el=en(10), codigo="L2").json()["movimientos"][0]
    c = local.ingresar(p, 1, vence_el=en(20)).json()["movimientos"][0]
    assert a["lote_id"] == b["lote_id"] != c["lote_id"]
    assert db.fetchval("select codigo from lotes where id = $1::uuid", a["lote_id"]) == "L1"
    assert local.saldo(p)["cantidad"] == 11


def test_ingreso_exige_vencimiento_si_controla(local):
    p = local.producto(vence=True)
    r = local.ingresar(p, 3)
    assert (r.status_code, _codigo(r)) == (422, "stock_requiere_vencimiento")


def test_ingreso_rechaza_vencimiento_si_no_controla(local):
    p = local.producto()
    r = local.ingresar(p, 3, vence_el=en(5))
    assert (r.status_code, _codigo(r)) == (422, "stock_vencimiento_no_aplica")


def test_tope_por_movimiento(local):
    p = local.producto()
    assert _codigo(local.ingresar(p, 100_001)) == "stock_sobre_tope"
    db.poner_config("stock_tope_movimiento", "50", local.id)
    try:
        assert local.ingresar(p, 50).status_code == 201
        assert _codigo(local.ingresar(p, 51)) == "stock_sobre_tope"
        assert _codigo(local.sacar(p, 51)) == "stock_sobre_tope"
        assert _codigo(local.contar(p, 51)) == "stock_sobre_tope"
    finally:
        db.quitar_config("stock_tope_movimiento", local.id)


@pytest.mark.parametrize("cantidad", [0, -3])
def test_cantidad_invalida(local, cantidad):
    p = local.producto()
    for r in (local.ingresar(p, cantidad), local.sacar(p, cantidad)):
        assert r.status_code == 422
        assert _codigo(r) == "stock_cantidad_invalida"
    assert local.saldo(p) is None or local.saldo(p)["cantidad"] == 0


# -------------------------------------------------------------------------------- salidas


def test_salida_resta_saldo_y_valida_tipo(local):
    p = local.producto()
    local.ingresar(p, 10)
    assert local.sacar(p, 3, tipo="consumo_personal").status_code == 201
    assert local.sacar(p, 2, tipo="ajuste").status_code == 201
    assert local.saldo(p)["cantidad"] == 5
    assert local.sacar(p, 1, tipo="compra").status_code == 422


def test_salida_fefo_elige_lote_que_vence_primero(local):
    p = local.producto(vence=True)
    local.ingresar(p, 5, vence_el=en(30))
    local.ingresar(p, 5, vence_el=en(10))
    r = local.sacar(p, 3)
    assert r.status_code == 201, r.text
    mov = r.json()["movimientos"]
    assert [m["cantidad"] for m in mov] == [-3]
    assert mov[0]["lote_id"] == _lote(local, p, HOY + datetime.timedelta(days=10))


def test_salida_reparte_entre_lotes(local):
    p = local.producto(vence=True)
    local.ingresar(p, 3, vence_el=en(10))
    local.ingresar(p, 4, vence_el=en(20))
    local.ingresar(p, 9, vence_el=en(30))
    r = local.sacar(p, 6)
    assert r.status_code == 201, r.text
    assert [m["cantidad"] for m in r.json()["movimientos"]] == [-3, -3]
    detalle = {s["vence_el"]: s["cantidad"] for s in local.saldo(p, lotes=True)["lotes"]}
    assert detalle == {en(20): 1, en(30): 9}


def test_salida_sin_lote_deja_para_el_final_el_saldo_sin_lote(local):
    p = local.producto()
    local.ingresar(p, 5)  # sin lote, mientras no controlaba vencimiento
    assert local.dueno.patch(f"{local.base}/productos/{p}", json={"controla_vencimiento": True})
    local.ingresar(p, 2, vence_el=en(10))
    r = local.sacar(p, 4)
    assert r.status_code == 201, r.text
    assert [(m["lote_id"] is None, m["cantidad"]) for m in r.json()["movimientos"]] == [
        (False, -2),
        (True, -2),
    ]
    assert local.saldo(p)["cantidad"] == 3


def test_salida_mayor_al_saldo_se_rechaza_entera(local):
    p = local.producto(vence=True)
    local.ingresar(p, 3, vence_el=en(10))
    local.ingresar(p, 3, vence_el=en(20))
    r = local.sacar(p, 7)
    assert (r.status_code, _codigo(r)) == (422, "stock_insuficiente")
    assert local.saldo(p)["cantidad"] == 6
    assert db.fetchval("select count(*) from movimientos_stock where cantidad < 0") == 0


def test_salida_sin_stock_no_deja_saldo_negativo(local):
    p = local.producto()
    assert _codigo(local.sacar(p, 1)) == "stock_insuficiente"


def test_salida_con_lote_explicito(local):
    p = local.producto(vence=True)
    local.ingresar(p, 5, vence_el=en(10))
    tarde = local.ingresar(p, 5, vence_el=en(30)).json()["movimientos"][0]["lote_id"]
    r = local.sacar(p, 2, lote_id=tarde)
    assert r.status_code == 201, r.text
    assert r.json()["movimientos"][0]["lote_id"] == tarde
    assert _codigo(local.sacar(p, 4, lote_id=tarde)) == "stock_insuficiente"


# --------------------------------------------------------------------------------- conteo


def test_conteo_registra_ajuste_por_diferencia(local):
    p = local.producto()
    local.ingresar(p, 10)
    r = local.contar(p, 7)
    assert r.status_code == 201, r.text
    assert [(m["tipo"], m["cantidad"]) for m in r.json()["movimientos"]] == [("ajuste", -3)]
    r = local.contar(p, 12)
    assert [(m["tipo"], m["cantidad"]) for m in r.json()["movimientos"]] == [("ajuste", 5)]
    assert local.saldo(p)["cantidad"] == 12
    r = local.contar(p, 0)
    assert r.json()["movimientos"][0]["cantidad"] == -12


def test_conteo_igual_no_genera_movimiento(local):
    p = local.producto()
    local.ingresar(p, 10)
    antes = _cuenta(p)
    r = local.contar(p, 10)
    assert r.status_code == 201
    assert r.json()["movimientos"] == []
    assert _cuenta(p) == antes


def test_conteo_de_un_lote(local):
    p = local.producto(vence=True)
    lote = local.ingresar(p, 5, vence_el=en(10)).json()["movimientos"][0]["lote_id"]
    r = local.contar(p, 2, lote_id=lote)
    assert [(m["lote_id"], m["cantidad"]) for m in r.json()["movimientos"]] == [(lote, -3)]


def test_conteo_de_lote_ajeno_es_inexistente(local):
    p = local.producto(vence=True)
    assert _codigo(local.contar(p, 2, lote_id="00000000-0000-0000-0000-000000000001")) == (
        "stock_lote_inexistente"
    )


# ----------------------------------------------------------------------------- idempotencia


def test_idempotencia_misma_clave(local):
    p = local.producto()
    cuerpo = {"producto_id": p, "cantidad": 10, "tipo": "compra"}
    a = local.post_clave("/stock/ingresos", cuerpo, "lote-1")
    b = local.post_clave("/stock/ingresos", cuerpo, "lote-1")
    assert (a.status_code, b.status_code) == (201, 201)
    assert a.json() == b.json()
    assert local.saldo(p)["cantidad"] == 10
    assert _cuenta(p) == 1
    otra = local.post_clave("/stock/ingresos", cuerpo, "lote-2")
    assert otra.status_code == 201
    assert local.saldo(p)["cantidad"] == 20


def test_idempotencia_en_salidas(local):
    p = local.producto()
    local.ingresar(p, 10)
    cuerpo = {"producto_id": p, "cantidad": 4, "tipo": "merma"}
    for _ in range(2):
        assert local.post_clave("/stock/salidas", cuerpo, "salida-1").status_code == 201
    assert local.saldo(p)["cantidad"] == 6


# -------------------------------------------------------------------- permisos y aislamiento


def test_cajero_ve_pero_no_ajusta(local):
    p = local.producto()
    local.ingresar(p, 5)
    assert local.ingresar(p, 1, quien=local.cajero).status_code == 403
    for ruta, cuerpo in (
        ("/stock/salidas", {"producto_id": p, "cantidad": 1, "tipo": "merma"}),
        ("/stock/conteos", {"producto_id": p, "contada": 1}),
    ):
        assert local.cajero.post(local.q(ruta), json=cuerpo).status_code == 403
    assert local.cajero.get(local.q("/stock")).status_code == 200
    assert local.cajero.get(local.q("/stock/vencimientos") + "&dias=30").status_code == 200
    assert local.saldo(p)["cantidad"] == 5


def test_aislamiento_entre_negocios(local, negocio, persona):
    otro = Local(negocio, persona)
    ajeno = otro.producto(vence=True)
    otro.ingresar(ajeno, 5, vence_el=en(10))
    lote_ajeno = _lote(otro, ajeno, HOY + datetime.timedelta(days=10))
    for r in (
        local.ingresar(ajeno, 1, vence_el=en(10)),
        local.sacar(ajeno, 1),
        local.contar(ajeno, 1),
    ):
        assert (r.status_code, _codigo(r)) == (404, "stock_producto_inexistente")
    propio = local.producto(vence=True)
    local.ingresar(propio, 5, vence_el=en(10))
    assert _codigo(local.sacar(propio, 1, lote_id=lote_ajeno)) == "stock_lote_inexistente"
    assert local.dueno.get(local.q("/stock") + f"&producto_id={ajeno}").json() == []
    assert local.dueno.get(local.base + f"/stock?sucursal_id={otro.sucursal}").status_code == 422


def test_lote_de_otra_sucursal_es_inexistente(local):
    otra = db.fetchval(
        "insert into sucursales (negocio_id, nombre) values ($1, 'Norte') returning id", local.id
    )
    p = local.producto(vence=True)
    local.ingresar(p, 5, vence_el=en(10))
    lote = _lote(local, p, HOY + datetime.timedelta(days=10))
    r = local.dueno.post(
        local.q("/stock/salidas", otra),
        json={"producto_id": p, "cantidad": 1, "tipo": "merma", "lote_id": lote},
    )
    assert (r.status_code, _codigo(r)) == (404, "stock_lote_inexistente")


def test_falta_la_sucursal(local):
    r = local.dueno.get(f"{local.base}/stock")
    assert r.status_code == 422
    assert _codigo(r) == "sucursal_invalida"


# --------------------------------------------------------------------- auditoria e integridad


def test_auditoria_de_stock(local):
    p = local.producto()
    local.ingresar(p, 10)
    local.sacar(p, 4)
    local.contar(p, 3)
    local.contar(p, 3)  # sin diferencia: no hay movimiento ni evento
    filas = db.fetch(
        "select accion, entidad_id from auditoria where entidad = 'stock'"
        " and negocio_id = $1 order by id",
        local.id,
    )
    assert [f["accion"] for f in filas] == ["stock.compra", "stock.merma", "stock.ajuste"]
    assert {f["entidad_id"] for f in filas} == {str(p)}


def test_auditoria_un_evento_por_operacion_aunque_reparta(local):
    p = local.producto(vence=True)
    local.ingresar(p, 3, vence_el=en(10))
    local.ingresar(p, 3, vence_el=en(20))
    local.sacar(p, 5)
    assert (
        db.fetchval(
            "select count(*) from auditoria where entidad = 'stock' and accion = 'stock.merma'"
            " and negocio_id = $1",
            local.id,
        )
        == 1
    )


def test_saldo_igual_suma_de_movimientos(local):
    p = local.producto(vence=True)
    local.ingresar(p, 10, vence_el=en(10))
    local.ingresar(p, 7, vence_el=en(20))
    local.sacar(p, 12)
    local.contar(p, 2, lote_id=local.saldo(p, lotes=True)["lotes"][0]["lote_id"])
    local.ingresar(p, 1, vence_el=en(10), tipo="devolucion")
    sumas = db.fetch(
        "select lote_id, sum(cantidad)::bigint as s from movimientos_stock"
        " where producto_id = $1::uuid group by lote_id order by lote_id",
        p,
    )
    saldos = db.fetch(
        "select lote_id, cantidad from stock_saldos where producto_id = $1::uuid order by lote_id",
        p,
    )
    assert [(f["lote_id"], f["s"]) for f in sumas] == [
        (f["lote_id"], f["cantidad"]) for f in saldos
    ]


def test_no_expone_costos(local):
    p = local.producto()
    local.ingresar(p, 3)
    texto = (
        local.cajero.get(local.q("/stock")).text
        + local.cajero.get(local.q("/stock/vencimientos") + "&dias=30").text
    )
    assert "costo" not in texto


# ------------------------------------------------------------------------- vencimientos


def test_vencimientos_lista_proximos_y_vencidos(local):
    p = local.producto(vence=True, nombre="Yogur")
    q = local.producto(vence=True, nombre="Queso")
    local.ingresar(p, 4, vence_el=en(-2))  # vencido
    local.ingresar(p, 5, vence_el=en(5))
    local.ingresar(p, 9, vence_el=en(90))  # fuera de la ventana
    local.ingresar(q, 2, vence_el=en(3))
    local.sacar(q, 2)  # lote sin saldo: no se lista
    r = local.dueno.get(local.q("/stock/vencimientos") + "&dias=30")
    assert r.status_code == 200, r.text
    filas = r.json()
    assert [(f["vence_el"], f["cantidad"], f["vencido"]) for f in filas] == [
        (en(-2), 4, True),
        (en(5), 5, False),
    ]
    assert filas[0]["producto_id"] == p and filas[0]["nombre"] == "Yogur"


# ------------------------------------------------------------------------------- productos


def test_controla_vencimiento_en_alta_patch_y_lectura(local):
    p = local.producto(vence=True)
    ficha = local.dueno.get(f"{local.base}/productos/{p}").json()
    assert ficha["controla_vencimiento"] is True
    r = local.dueno.patch(f"{local.base}/productos/{p}", json={"controla_vencimiento": False})
    assert r.status_code == 200 and r.json()["controla_vencimiento"] is False
    sin = local.producto()
    assert local.dueno.get(f"{local.base}/productos/{sin}").json()["controla_vencimiento"] is False
    lista = local.dueno.get(f"{local.base}/productos").json()
    assert {x["id"]: x["controla_vencimiento"] for x in lista}[sin] is False
