"""Ofertas por sucursal contra la API y la base reales: alta en varias, lista y baja."""

import datetime
import itertools

import pytest

from tests import db

_secuencia = itertools.count(1)
AHORA = datetime.datetime.now(datetime.UTC).replace(microsecond=0)


def _dv(base: str) -> str:
    suma = sum(int(c) * (3 if i % 2 == 0 else 1) for i, c in enumerate(reversed(base)))
    return base + str((10 - suma % 10) % 10)


def en(dias: int) -> str:
    return (AHORA + datetime.timedelta(days=dias)).isoformat()


def _momento(valor: str) -> datetime.datetime:
    return datetime.datetime.fromisoformat(valor)


class Local:
    """Un negocio con dos sucursales (Central y Norte), dueño, moderador, cajero y un producto."""

    def __init__(self, negocio, persona):
        self.id, central = negocio()
        self.central = str(central)
        self.dueno, self.moderador, self.cajero = persona(), persona(), persona()
        db.dar_rol(self.dueno.id, self.id, "dueno")
        db.dar_rol(self.moderador.id, self.id, "moderador")
        db.dar_rol(self.cajero.id, self.id, "cajero")
        self.base = f"/v1/negocios/{self.id}"
        self.norte = self.sucursal("Norte")
        self.producto = self.nuevo_producto()

    def sucursal(self, nombre, negocio_id=None):
        return db.fetchval(
            "insert into sucursales (negocio_id, nombre) values ($1, $2) returning id::text",
            negocio_id or self.id,
            nombre,
        )

    def nuevo_producto(self, negocio_id=None):
        return db.fetchval(
            "insert into productos (negocio_id, ean, nombre) values ($1, $2, 'Yerba') "
            "returning id::text",
            negocio_id or self.id,
            _dv(f"79996{next(_secuencia) + 1000:07d}"),
        )

    def ofertar(self, sucursales=..., quien=None, **kw):
        cuerpo = {
            "producto_id": self.producto,
            "precio_centavos": 1500,
            "sucursal_ids": [self.central] if sucursales is ... else sucursales,
            **kw,
        }
        return (quien or self.dueno).post(f"{self.base}/promociones", json=cuerpo)

    def ofertas(self, consulta="", quien=None):
        r = (quien or self.dueno).get(f"{self.base}/promociones{consulta}")
        assert r.status_code == 200, r.text
        return r.json()

    def baja(self, promocion, quien=None):
        return (quien or self.dueno).delete(f"{self.base}/promociones/{promocion}")

    def total(self):
        return db.fetchval("select count(*) from promociones where negocio_id = $1", self.id)


@pytest.fixture
def local(negocio, persona):
    return Local(negocio, persona)


def _error(r):
    return r.status_code, r.json()["detail"]["codigo"]


def test_oferta_en_una_sucursal(local):
    antes = datetime.datetime.now(datetime.UTC) - datetime.timedelta(seconds=5)
    r = local.ofertar()
    assert r.status_code == 201, r.text
    (o,) = r.json()
    assert (o["sucursal_id"], o["producto_id"], o["precio_centavos"]) == (
        local.central,
        local.producto,
        1500,
    )
    assert (o["hasta"], o["vigente"]) == (None, True)
    # sin `desde`, empieza ahora
    assert antes <= _momento(o["desde"]) <= datetime.datetime.now(datetime.UTC)
    assert local.ofertas() == [o]


def test_oferta_en_varias_comparte_grupo(local):
    r = local.ofertar([local.central, local.norte, local.central], desde=en(1), hasta=en(3))
    assert r.status_code == 201, r.text
    filas = r.json()
    assert sorted(f["sucursal_id"] for f in filas) == sorted([local.central, local.norte])
    assert len({f["grupo_id"] for f in filas}) == 1
    assert {(_momento(f["desde"]), _momento(f["hasta"])) for f in filas} == {
        (_momento(en(1)), _momento(en(3)))
    }
    assert {f["vigente"] for f in filas} == {False}


def test_oferta_en_todas(local):
    r = local.ofertar(None, todas=True)
    assert r.status_code == 201, r.text
    assert sorted(f["sucursal_id"] for f in r.json()) == sorted([local.central, local.norte])
    assert len({f["grupo_id"] for f in r.json()}) == 1


def test_sucursal_creada_despues_no_hereda(local):
    local.ofertar(None, todas=True)
    sur = local.sucursal("Sur")
    assert sur not in {o["sucursal_id"] for o in local.ofertas()}
    assert local.total() == 2


def test_solape_en_una_rechaza_el_grupo_entero(local):
    assert local.ofertar([local.norte], desde=en(1), hasta=en(5)).status_code == 201
    r = local.ofertar([local.central, local.norte], desde=en(4), hasta=en(8))
    assert _error(r) == (409, "promocion_solapada")
    assert local.total() == 1
    assert _error(local.ofertar(None, todas=True)) == (409, "promocion_solapada")
    assert local.total() == 1


@pytest.mark.parametrize("cuerpo", [{}, {"sucursal_ids": []}, {"todas": False}])
def test_oferta_sin_sucursales(local, cuerpo):
    r = local.dueno.post(
        f"{local.base}/promociones",
        json={"producto_id": local.producto, "precio_centavos": 100, **cuerpo},
    )
    assert _error(r) == (422, "promocion_sin_sucursales")
    assert local.total() == 0


def test_todas_y_una_lista_a_la_vez_es_ambiguo(local):
    assert _error(local.ofertar([local.central], todas=True)) == (422, "dato_invalido")
    assert local.total() == 0


def test_sucursal_o_producto_ajeno(local, negocio):
    otro, ajena = negocio()
    ajeno = local.nuevo_producto(otro)
    r = local.ofertar([local.central, str(ajena)])
    assert _error(r) == (422, "sucursal_invalida")
    assert _error(local.ofertar(producto_id=ajeno)) == (404, "producto_negocio_inexistente")
    r = local.dueno.get(f"{local.base}/promociones?producto_id={ajeno}")
    assert _error(r) == (404, "producto_negocio_inexistente")
    assert local.total() == 0


@pytest.mark.parametrize(
    "fechas",
    [
        {"desde": en(3), "hasta": en(2)},
        {"desde": en(3), "hasta": en(3)},
        {"hasta": en(-1)},  # sin `desde` empieza ahora
        {"desde": "2027-01-01T10:00:00"},  # sin zona horaria
        {"hasta": "2027-01-01T10:00:00"},
        {"desde": en(1), "hasta": "2027-01-01T10:00:00"},
        {"desde": "0001-01-01T00:00:00+14:00"},  # no entra en UTC
    ],
)
def test_fechas_invalidas(local, fechas):
    assert _error(local.ofertar(**fechas)) == (422, "promocion_fechas_invalidas")
    assert local.total() == 0


@pytest.mark.parametrize("precio", [0, -5, 10**12])
def test_precio_invalido(local, precio):
    assert _error(local.ofertar(precio_centavos=precio)) == (422, "dato_invalido")


def test_lista_filtra_por_producto_y_vigencia(local):
    otro = local.nuevo_producto()
    vigente = local.ofertar(desde=en(-1), hasta=en(1)).json()[0]["id"]
    vencida = local.ofertar(desde=en(-5), hasta=en(-4)).json()[0]["id"]
    futura = local.ofertar(desde=en(5)).json()[0]["id"]
    de_otro = local.ofertar(producto_id=otro).json()[0]["id"]

    def ids(consulta=""):
        return {o["id"] for o in local.ofertas(consulta)}

    assert ids() == {vigente, vencida, futura, de_otro}
    assert ids(f"?producto_id={local.producto}") == {vigente, vencida, futura}
    assert ids("?vigentes=true") == {vigente, de_otro}
    assert ids(f"?vigentes=true&producto_id={local.producto}") == {vigente}


def test_permisos_de_ofertas(local):
    assert _error(local.ofertar(quien=local.cajero)) == (403, "sin_permiso")
    r = local.ofertar(quien=local.moderador)
    assert r.status_code == 201, r.text
    promocion = r.json()[0]["id"]
    assert [o["id"] for o in local.ofertas(quien=local.cajero)] == [promocion]
    assert _error(local.baja(promocion, quien=local.cajero)) == (403, "sin_permiso")
    assert local.total() == 1


def test_rol_acotado_a_una_sucursal(local, persona):
    encargado = persona()
    db.dar_rol(encargado.id, local.id, "moderador", local.central)
    en_norte = local.ofertar([local.norte]).json()[0]["id"]
    for r in (
        local.ofertar([local.norte], quien=encargado, desde=en(-9), hasta=en(-8)),
        local.ofertar([local.central, local.norte], quien=encargado),
        local.ofertar(None, todas=True, quien=encargado),
        local.baja(en_norte, quien=encargado),
    ):
        assert _error(r) == (403, "sin_permiso")
    assert local.total() == 1
    r = local.ofertar(quien=encargado)
    assert r.status_code == 201, r.text
    assert local.baja(r.json()[0]["id"], quien=encargado).status_code == 204


def test_baja_de_oferta(local):
    filas = local.ofertar(None, todas=True).json()
    primera, segunda = (f["id"] for f in filas)
    assert local.baja(primera).status_code == 204
    assert [o["id"] for o in local.ofertas()] == [segunda]
    assert _error(local.baja(primera)) == (404, "promocion_inexistente")


def test_baja_de_oferta_ajena(local, negocio, persona):
    promocion = local.ofertar().json()[0]["id"]
    otro = Local(negocio, persona)
    assert _error(otro.baja(promocion)) == (404, "promocion_inexistente")
    assert otro.ofertas() == []
    assert local.total() == 1


def test_auditoria_de_oferta(local):
    filas = local.ofertar(None, todas=True, hasta=en(2)).json()
    local.baja(filas[0]["id"])
    rastro = db.fetch(
        "select accion, entidad_id, sucursal_id::text, antes::text, despues::text "
        "from auditoria where negocio_id = $1 and entidad = 'promocion' order by id",
        local.id,
    )
    assert [a["accion"] for a in rastro] == ["promocion.crear"] * 2 + ["promocion.borrar"]
    assert {(a["entidad_id"], a["sucursal_id"]) for a in rastro[:2]} == {
        (f["id"], f["sucursal_id"]) for f in filas
    }
    assert "1500" in rastro[0]["despues"] and filas[0]["grupo_id"] in rastro[0]["despues"]
    baja = rastro[2]
    assert (baja["entidad_id"], baja["sucursal_id"]) == (filas[0]["id"], filas[0]["sucursal_id"])
    assert "1500" in baja["antes"] and baja["despues"] is None
