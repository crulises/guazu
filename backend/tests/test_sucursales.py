"""Sucursales de un negocio contra la API y la base reales: alta, edicion y ubicacion."""

import pytest

from tests import db

PALMA = {"lat": -25.2822, "lng": -57.6351}


class Local:
    """Un negocio con su dueño, un moderador y un cajero."""

    def __init__(self, negocio, persona):
        self.id, self.sucursal = negocio()
        self.dueno, self.moderador, self.cajero = persona(), persona(), persona()
        db.dar_rol(self.dueno.id, self.id, "dueno")
        db.dar_rol(self.moderador.id, self.id, "moderador")
        db.dar_rol(self.cajero.id, self.id, "cajero")
        self.base = f"/v1/negocios/{self.id}/sucursales"

    def alta(self, quien=None, **kw):
        cuerpo = {"nombre": "Norte", **PALMA, **kw}
        cuerpo = {k: v for k, v in cuerpo.items() if v is not ...}
        return (quien or self.dueno).post(self.base, json=cuerpo)

    def editar(self, sucursal, cuerpo, quien=None):
        return (quien or self.dueno).patch(f"{self.base}/{sucursal}", json=cuerpo)

    def listar(self, quien=None):
        r = (quien or self.dueno).get(self.base)
        assert r.status_code == 200, r.text
        return {s["id"]: s for s in r.json()}

    def total(self):
        return db.fetchval("select count(*) from sucursales where negocio_id = $1", self.id)


@pytest.fixture
def local(negocio, persona):
    return Local(negocio, persona)


def _error(r):
    return r.status_code, r.json()["detail"]["codigo"]


def test_alta_de_sucursal(local):
    r = local.alta(nombre="  Norte ", direccion=" Palma 123 ")
    assert r.status_code == 201, r.text
    s = r.json()
    assert (s["nombre"], s["direccion"]) == ("Norte", "Palma 123")
    assert (s["activa"], s["completa"]) == (True, True)
    assert (s["lat"], s["lng"]) == pytest.approx((PALMA["lat"], PALMA["lng"]))
    assert local.listar()[s["id"]] == s


@pytest.mark.parametrize(
    "faltan", [{"lat": ..., "lng": ...}, {"lat": ...}, {"lng": ...}, {"lat": None, "lng": None}]
)
def test_alta_de_sucursal_exige_ubicacion(local, faltan):
    assert _error(local.alta(**faltan)) == (422, "sucursal_ubicacion_invalida")
    assert local.total() == 1


@pytest.mark.parametrize(
    "malas", [{"lat": 90.1}, {"lat": -90.1}, {"lng": 180.1}, {"lng": -180.1}, {"lat": "NaN"}]
)
def test_coordenadas_fuera_de_rango(local, malas):
    assert _error(local.alta(**malas)) == (422, "sucursal_ubicacion_invalida")
    assert local.total() == 1


def test_coordenadas_en_el_borde(local):
    assert local.alta(lat=-90, lng=180).status_code == 201


@pytest.mark.parametrize("nombre", [..., "", "   "])
def test_alta_sin_nombre(local, nombre):
    assert _error(local.alta(nombre=nombre)) == (422, "sucursal_nombre_requerido")


def test_editar_ubicacion_de_la_sucursal_existente(local):
    central = str(local.sucursal)
    antes = local.listar()[central]
    assert (antes["lat"], antes["lng"], antes["completa"]) == (None, None, False)
    r = local.editar(central, PALMA)
    assert r.status_code == 200, r.text
    s = r.json()
    assert (s["nombre"], s["completa"]) == ("Central", True)
    assert (s["lat"], s["lng"]) == pytest.approx((PALMA["lat"], PALMA["lng"]))


@pytest.mark.parametrize(
    "cuerpo",
    [
        {"lat": 1},
        {"lng": 1},
        {"lat": None, "lng": None},
        {"lat": 1, "lng": None},
        {"lat": 91, "lng": 0},
    ],
)
def test_en_la_edicion_las_coordenadas_van_juntas(local, cuerpo):
    s = local.alta().json()
    assert _error(local.editar(s["id"], cuerpo)) == (422, "sucursal_ubicacion_invalida")
    assert local.listar()[s["id"]] == s


def test_editar_otros_datos_conserva_la_ubicacion(local):
    s = local.alta(direccion="Palma 123").json()
    r = local.editar(s["id"], {"nombre": "Sur", "activa": False})
    assert r.status_code == 200, r.text
    assert r.json() == {**s, "nombre": "Sur", "activa": False, "completa": False}
    r = local.editar(s["id"], {"direccion": None, "activa": True})
    assert (r.json()["direccion"], r.json()["completa"]) == (None, True)


def test_editar_con_nombre_vacio(local):
    r = local.editar(local.sucursal, {"nombre": " "})
    assert _error(r) == (422, "sucursal_nombre_requerido")


def test_cajero_no_gestiona_sucursales(local):
    for quien in (local.cajero, local.moderador):
        assert _error(local.alta(quien=quien)) == (403, "sin_permiso")
        assert _error(local.editar(local.sucursal, PALMA, quien=quien)) == (403, "sin_permiso")
        assert str(local.sucursal) in local.listar(quien)
    assert local.total() == 1


def test_sin_membresia_no_se_listan(local, persona):
    assert _error(persona().get(local.base)) == (403, "sin_permiso")


def test_dueno_de_una_sola_sucursal(local, persona):
    """Con el rol acotado a una sucursal se edita esa, ni otra ni se crean nuevas."""
    otra = local.alta().json()["id"]
    encargado = persona()
    db.dar_rol(encargado.id, local.id, "dueno", local.sucursal)
    assert local.editar(local.sucursal, PALMA, quien=encargado).status_code == 200
    assert _error(local.editar(otra, PALMA, quien=encargado)) == (403, "sin_permiso")
    assert _error(local.alta(quien=encargado)) == (403, "sin_permiso")


def test_sucursal_de_otro_negocio(local, negocio):
    _, ajena = negocio()
    assert _error(local.editar(ajena, {"nombre": "Mia"})) == (422, "sucursal_invalida")
    assert str(ajena) not in local.listar()
    assert db.fetchval("select nombre from sucursales where id = $1", ajena) == "Central"


def test_auditoria_de_sucursal(local):
    s = local.alta().json()["id"]
    local.editar(s, {"nombre": "Sur", "lat": 1.5, "lng": 2.5})
    local.editar(s, {"nombre": "Sur", "lat": 1.5, "lng": 2.5})  # nada cambia: no se anota
    local.editar(s, {})
    filas = db.fetch(
        "select accion, sucursal_id::text, antes::text, despues::text from auditoria "
        "where negocio_id = $1 and entidad = 'sucursal' and entidad_id = $2 order by id",
        local.id,
        s,
    )
    assert [f["accion"] for f in filas] == ["sucursal.crear", "sucursal.editar"]
    assert {f["sucursal_id"] for f in filas} == {s}
    assert '"Norte"' in filas[0]["despues"]
    assert '"Norte"' in filas[1]["antes"] and "-25.2822" in filas[1]["antes"]
    assert '"Sur"' in filas[1]["despues"] and "1.5" in filas[1]["despues"]
