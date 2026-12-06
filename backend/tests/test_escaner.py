"""Lectura del escaner contra la API y la base reales: sucursales cercanas, listado, precio por
EAN con registro del escaneo, limites y privacidad de la ubicacion."""

import datetime
import itertools
import logging
import uuid

import asyncpg
import pytest

from app.services import escaner
from tests import db

AHORA = datetime.datetime.now(datetime.UTC).replace(microsecond=0)
DIA = datetime.timedelta(days=1)
METROS_POR_GRADO = 111_195

_secuencia = itertools.count(1)


def _dv(base: str) -> str:
    suma = sum(int(c) * (3 if i % 2 == 0 else 1) for i, c in enumerate(reversed(base)))
    return base + str((10 - suma % 10) % 10)


def _ean() -> str:
    return _dv(f"79995{next(_secuencia) + 1000:07d}")


def _punto_libre() -> tuple[float, float]:
    """Un punto en el mar, lejos de las sucursales de otros tests o del seed."""
    azar = uuid.uuid4().int
    return -40 - (azar % 100_000) / 10_000, -30 - (azar // 100_000 % 100_000) / 10_000


class Mundo:
    """Un negocio con una sucursal completa en un punto al azar y un cliente anonimo."""

    def __init__(self, negocio, persona):
        self.nuevo_negocio = negocio
        self.id, central = negocio()
        self.central = str(central)
        self.lat, self.lng = _punto_libre()
        self.ubicar(self.central, 0)
        self.cliente = persona()

    def ubicar(self, sucursal, metros):
        """Pone la sucursal a `metros` al norte del punto del mundo."""
        db.sql(
            "update sucursales set ubicacion = st_setsrid(st_makepoint($2, $3), 4326)::geography"
            " where id = $1::uuid",
            sucursal,
            self.lng,
            self.lat + metros / METROS_POR_GRADO,
        )

    def sucursal(self, nombre="Norte", metros=1000, activa=True, direccion=None, negocio=None):
        sucursal = db.fetchval(
            "insert into sucursales (negocio_id, nombre, activa, direccion)"
            " values ($1, $2, $3, $4) returning id::text",
            negocio or self.id,
            nombre,
            activa,
            direccion,
        )
        if metros is not None:
            self.ubicar(sucursal, metros)
        return sucursal

    def producto(self, precio=2000, ean=None, activo=True, imagen=None, negocio=None):
        negocio = negocio or self.id
        ean = ean or _ean()
        catalogo = None
        if imagen:
            catalogo = db.fetchval(
                "insert into catalogo_global (ean, nombre, imagen_url, origen)"
                " values ($1, 'Yerba', $2, 'off') returning id",
                ean,
                imagen,
            )
        producto = db.fetchval(
            "insert into productos (negocio_id, ean, nombre, marca, activo, catalogo_id)"
            " values ($1, $2, 'Yerba', 'Pampa', $3, $4) returning id::text",
            negocio,
            ean,
            activo,
            catalogo,
        )
        self.precio(producto, precio, negocio)
        return producto, ean

    def precio(self, producto, centavos, negocio=None):
        db.sql(
            "insert into precios_vigentes"
            " (producto_id, negocio_id, precio_centavos, origen, motivo_sin_precio,"
            "  costo_base_centavos, margen_bp)"
            " values ($1::uuid, $2, $3::bigint,"
            "  case when $3::bigint is not null then 'manual' end,"
            "  case when $3::bigint is null then 'sin_costo' end, 1000, 5000)"
            " on conflict (producto_id) do update set precio_centavos = excluded.precio_centavos,"
            "  origen = excluded.origen, motivo_sin_precio = excluded.motivo_sin_precio",
            producto,
            negocio or self.id,
            centavos,
        )

    def oferta(self, producto, precio, desde=-1, hasta=1, sucursal=None):
        return db.fetchval(
            "insert into promociones (negocio_id, sucursal_id, producto_id, grupo_id,"
            " precio_centavos, desde, hasta)"
            " values ($1, $2, $3, gen_random_uuid(), $4, $5, $6) returning id::text",
            self.id,
            sucursal or self.central,
            producto,
            precio,
            AHORA + desde * DIA,
            None if hasta is None else AHORA + hasta * DIA,
        )

    def cercanas(self, metros=0, precision=None, quien=None):
        cuerpo = {"lat": self.lat + metros / METROS_POR_GRADO, "lng": self.lng}
        if precision is not None:
            cuerpo["precision_m"] = precision
        r = (quien or self.cliente).post("/v1/sucursales/cercanas", json=cuerpo)
        assert r.status_code == 200, r.text
        return r.json()

    def listado(self, quien=None):
        r = (quien or self.cliente).get("/v1/sucursales")
        assert r.status_code == 200, r.text
        return r.json()

    def escanear(self, ean, sucursal=None, modo="cercania", quien=None, **kw):
        return (quien or self.cliente).post(
            f"/v1/sucursales/{sucursal or self.central}/escaneos",
            json={"ean": ean, "modo": modo, **kw},
        )

    def leer(self, ean, **kw):
        r = self.escanear(ean, **kw)
        assert r.status_code == 200, r.text
        return r.json()

    def eventos(self):
        return db.fetch(
            "select * from escaneos where negocio_id = $1 order by created_at, id", self.id
        )


@pytest.fixture
def mundo(negocio, persona):
    m = Mundo(negocio, persona)
    yield m
    # Los productos apuntan al catalogo: se borran antes que sus fichas
    fichas = db.fetch(
        "select catalogo_id from productos where negocio_id = $1 and catalogo_id is not null", m.id
    )
    if fichas:
        db.escribir("historial", ("delete from escaneos where negocio_id = $1", m.id))
        db.sql("delete from promociones where negocio_id = $1", m.id)
        db.sql("delete from productos where negocio_id = $1", m.id)
        db.sql("delete from catalogo_global where id = any($1)", [f["catalogo_id"] for f in fichas])


def _ids(sucursales):
    return [s["id"] for s in sucursales]


def _error(r):
    return r.status_code, r.json()["detail"]["codigo"]


# ------------------------------------------------------------------------- cercanas
def test_cercanas_ordena_por_distancia(mundo):
    mundo.ubicar(mundo.central, 30)
    pegada = mundo.sucursal("Pegada", metros=5, direccion="Palma 123")
    mundo.sucursal("Lejos", metros=500)
    r = mundo.cercanas()
    assert r["confiable"] is True
    assert _ids(r["sucursales"]) == [pegada, mundo.central]
    primera = r["sucursales"][0]
    assert set(primera) == {"id", "negocio_id", "negocio", "nombre", "direccion", "distancia_m"}
    assert (primera["nombre"], primera["direccion"]) == ("Pegada", "Palma 123")
    assert primera["negocio_id"] == str(mundo.id)
    assert primera["distancia_m"] == pytest.approx(5, abs=2)
    assert r["unica"] is None


def test_fuera_de_radio_no_es_confiable(mundo):
    r = mundo.cercanas(metros=80)
    assert (r["confiable"], r["sucursales"]) == (False, [])


@pytest.mark.parametrize(
    ("metros", "precision", "entra"),
    [
        (80, None, False),
        (80, 40, True),
        (80, 20, False),
        (190, 150, True),
        (220, 150, False),
    ],
)
def test_precision_amplia_hasta_el_tope(mundo, metros, precision, entra):
    r = mundo.cercanas(metros=metros, precision=precision)
    assert (r["confiable"], bool(r["sucursales"])) == (entra, entra)


def test_ampliacion_nunca_pasa_el_tope(mundo):
    db.poner_config("ubicacion_precision_max_m", "100000")
    try:
        assert mundo.cercanas(metros=190, precision=90000)["confiable"] is True
        assert mundo.cercanas(metros=220, precision=90000)["confiable"] is False
    finally:
        db.quitar_config("ubicacion_precision_max_m")


@pytest.mark.parametrize("precision", [151, 100_000, 1e308])
def test_precision_peor_que_el_maximo(mundo, precision):
    r = mundo.cercanas(precision=precision)
    assert (r["confiable"], r["sucursales"]) == (False, [])


def test_radio_configurable(mundo):
    db.poner_config("ubicacion_radio_m", "100")
    try:
        assert _ids(mundo.cercanas(metros=80)["sucursales"]) == [mundo.central]
    finally:
        db.quitar_config("ubicacion_radio_m")


def test_cercanas_devuelve_como_maximo_veinte(mundo):
    for i in range(21):
        mundo.sucursal(f"S{i}", metros=i)
    assert len(mundo.cercanas()["sucursales"]) == 20


def test_sucursal_unica_se_informa(mundo):
    otras = db.fetch(
        "select id from sucursales where activa and ubicacion is not null and id <> $1::uuid",
        mundo.central,
    )
    ids = [f["id"] for f in otras]
    # Se apartan las de otros origenes (seed o datos cargados) mientras dura el test
    db.sql("update sucursales set activa = false where id = any($1)", ids)
    try:
        r = mundo.cercanas(metros=5000)
        assert (r["confiable"], r["sucursales"]) == (False, [])
        assert r["unica"]["id"] == mundo.central
        assert "distancia_m" not in r["unica"]
        assert mundo.cercanas(precision=100_000)["unica"]["id"] == mundo.central
        mundo.sucursal("Otra", metros=9000)
        assert mundo.cercanas()["unica"] is None
    finally:
        db.sql("update sucursales set activa = true where id = any($1)", ids)


@pytest.mark.parametrize(
    "cuerpo",
    [
        {},
        {"lat": 1},
        {"lat": 91, "lng": 0},
        {"lat": 0, "lng": 181},
        {"lat": 0, "lng": 0, "precision_m": -1},
    ],
)
def test_cercanas_rechaza_coordenadas_invalidas(mundo, cuerpo):
    r = mundo.cliente.post("/v1/sucursales/cercanas", json=cuerpo)
    assert _error(r) == (422, "dato_invalido")


# ------------------------------------------------------------------------- listado
def test_incompleta_o_inactiva_no_se_lista(mundo):
    sin_ubicacion = mundo.sucursal("Sin ubicacion", metros=None)
    inactiva = mundo.sucursal("Cerrada", metros=10, activa=False)
    otro, otra_sucursal = mundo.nuevo_negocio()
    mundo.ubicar(str(otra_sucursal), 20)
    db.sql("update negocios set activo = false where id = $1", otro)
    ocultas = {sin_ubicacion, inactiva, str(otra_sucursal)}

    listadas = _ids(mundo.listado()["sucursales"])
    assert mundo.central in listadas and not ocultas & set(listadas)
    assert _ids(mundo.cercanas()["sucursales"]) == [mundo.central]
    _, ean = mundo.producto()
    for sucursal in (*ocultas, str(uuid.uuid4())):
        r = mundo.escanear(ean, sucursal=sucursal)
        assert _error(r) == (404, "sucursal_no_disponible")
    assert mundo.eventos() == []


def test_listado_solo_tiene_datos_publicos(mundo):
    (s,) = [x for x in mundo.listado()["sucursales"] if x["id"] == mundo.central]
    assert set(s) == {"id", "negocio_id", "negocio", "nombre", "direccion"}


def test_listado_marca_la_ultima_escaneada(mundo, persona):
    assert mundo.listado()["ultima_id"] is None
    norte = mundo.sucursal()
    _, ean = mundo.producto()
    mundo.leer(ean, sucursal=norte, modo="manual")
    assert mundo.listado()["ultima_id"] == norte
    mundo.leer(ean)
    assert mundo.listado()["ultima_id"] == mundo.central
    assert mundo.listado(quien=persona())["ultima_id"] is None
    db.sql("update sucursales set activa = false where id = $1::uuid", mundo.central)
    assert mundo.listado()["ultima_id"] is None


# ------------------------------------------------------------------------- escaneo
def test_escaneo_devuelve_precio_sin_costo(mundo):
    producto, ean = mundo.producto(precio=2000, imagen="https://example.test/yerba.jpg")
    r = mundo.leer(ean, precision_m=12.6)
    assert r == {
        "estado": "ok",
        "ean": ean,
        "nombre": "Yerba",
        "marca": "Pampa",
        "imagen_url": "https://example.test/yerba.jpg",
        "precio_centavos": 2000,
        "precio_lista_centavos": None,
        "oferta_hasta": None,
        "sucursal": {
            "id": mundo.central,
            "negocio_id": str(mundo.id),
            "negocio": r["sucursal"]["negocio"],
            "nombre": "Central",
            "direccion": None,
        },
    }
    assert not [k for k in (*r, *r["sucursal"]) if any(p in k for p in ("cost", "marg", "stock"))]
    (e,) = mundo.eventos()
    assert (str(e["sucursal_id"]), str(e["usuario_id"])) == (mundo.central, mundo.cliente.id)
    assert (e["ean"], str(e["producto_id"]), e["precio_centavos"]) == (ean, producto, 2000)
    assert (e["promocion_id"], e["precision_m"], e["modo"]) == (None, 13, "cercania")


@pytest.mark.parametrize("modo", ["cercania", "manual", "ultima", "unica"])
def test_se_guarda_como_se_eligio_la_sucursal(mundo, modo):
    _, ean = mundo.producto()
    mundo.leer(ean, modo=modo)
    (e,) = mundo.eventos()
    assert (e["modo"], e["precision_m"]) == (modo, None)


def test_precision_enorme_se_acota(mundo):
    _, ean = mundo.producto()
    mundo.leer(ean, precision_m=1e30)
    assert mundo.eventos()[0]["precision_m"] == 1_000_000


@pytest.mark.parametrize(
    "extra", [{"modo": "gps"}, {"precision_m": -1}, {"ean": "1" * 40}, {"modo": None}]
)
def test_escaneo_mal_formado(mundo, extra):
    cuerpo = {"ean": _ean(), "modo": "manual", **extra}
    r = mundo.cliente.post(f"/v1/sucursales/{mundo.central}/escaneos", json=cuerpo)
    assert _error(r) == (422, "dato_invalido")
    assert mundo.eventos() == []


def test_cambio_de_precio_se_ve_en_el_escaneo_siguiente(mundo):
    producto, ean = mundo.producto(precio=2000)
    assert mundo.leer(ean)["precio_centavos"] == 2000
    mundo.precio(producto, 2500)
    assert mundo.leer(ean)["precio_centavos"] == 2500
    assert [e["precio_centavos"] for e in mundo.eventos()] == [2000, 2500]


def test_oferta_vigente_futura_y_vencida(mundo):
    producto, ean = mundo.producto(precio=2000)
    mundo.oferta(producto, 100, desde=-5, hasta=-3)
    mundo.oferta(producto, 200, desde=3, hasta=5)
    r = mundo.leer(ean)
    assert (r["precio_centavos"], r["precio_lista_centavos"]) == (2000, None)
    vigente = mundo.oferta(producto, 1500)
    r = mundo.leer(ean)
    assert (r["estado"], r["precio_centavos"], r["precio_lista_centavos"]) == ("ok", 1500, 2000)
    assert datetime.datetime.fromisoformat(r["oferta_hasta"]) == AHORA + DIA
    e = mundo.eventos()[-1]
    assert (str(e["promocion_id"]), e["precio_centavos"]) == (vigente, 1500)
    db.sql("delete from promociones where id = $1::uuid", vigente)
    r = mundo.leer(ean)
    assert (r["precio_centavos"], r["oferta_hasta"]) == (2000, None)


def test_oferta_sin_fin(mundo):
    producto, ean = mundo.producto(precio=2000)
    mundo.oferta(producto, 1500, hasta=None)
    r = mundo.leer(ean)
    assert (r["precio_centavos"], r["oferta_hasta"]) == (1500, None)


def test_oferta_de_otra_sucursal_no_aplica(mundo):
    producto, ean = mundo.producto(precio=2000)
    norte = mundo.sucursal()
    mundo.oferta(producto, 1500, sucursal=norte)
    assert mundo.leer(ean)["precio_centavos"] == 2000
    assert mundo.leer(ean, sucursal=norte)["precio_centavos"] == 1500


@pytest.mark.parametrize("oferta", [2000, 2600])
def test_oferta_mas_cara_no_aplica(mundo, oferta):
    producto, ean = mundo.producto(precio=2000)
    mundo.oferta(producto, oferta)
    r = mundo.leer(ean)
    assert (r["precio_centavos"], r["precio_lista_centavos"], r["oferta_hasta"]) == (
        2000,
        None,
        None,
    )
    assert mundo.eventos()[0]["promocion_id"] is None


def test_oferta_sin_precio_vigente(mundo):
    producto, ean = mundo.producto(precio=None)
    mundo.oferta(producto, 1500)
    r = mundo.leer(ean)
    assert (r["estado"], r["precio_centavos"], r["precio_lista_centavos"]) == ("ok", 1500, None)


def test_upca_encuentra_ean13(mundo):
    upca = _dv(f"9995{next(_secuencia) + 1000:07d}")
    mundo.producto(ean="0" + upca)
    r = mundo.leer(upca)
    assert (r["estado"], r["ean"]) == ("ok", "0" + upca)


def test_gtin14_encuentra_ean13(mundo):
    _, ean = mundo.producto()
    assert mundo.leer("0" + ean)["estado"] == "ok"


def test_no_encontrado_y_sin_precio_registran_escaneo(mundo):
    ausente = _ean()
    inactivo, ean_inactivo = mundo.producto(activo=False)
    sin_precio, ean_sin_precio = mundo.producto(precio=None)
    sin_fila, ean_sin_fila = mundo.producto()
    db.sql("delete from precios_vigentes where producto_id = $1::uuid", sin_fila)
    otro, _ = mundo.nuevo_negocio()
    _, ean_ajeno = mundo.producto(negocio=otro)

    for ean in (ausente, ean_inactivo, ean_ajeno):
        r = mundo.leer(ean)
        assert (r["estado"], r["ean"]) == ("no_encontrado", ean)
        assert (r["nombre"], r["marca"], r["imagen_url"], r["precio_centavos"]) == (None,) * 4
    for ean in (ean_sin_precio, ean_sin_fila):
        r = mundo.leer(ean)
        assert (r["estado"], r["nombre"], r["precio_centavos"]) == ("sin_precio", "Yerba", None)
    eventos = mundo.eventos()
    assert [e["precio_centavos"] for e in eventos] == [None] * 5
    assert [e["producto_id"] and str(e["producto_id"]) for e in eventos] == [
        None,
        inactivo,
        None,
        sin_precio,
        sin_fila,
    ]


def test_escaner_no_consulta_open_food_facts(mundo, monkeypatch):
    async def prohibido(*a, **kw):
        raise AssertionError("el escaner no consulta fuentes externas")

    monkeypatch.setattr(mundo.cliente.client.app.state.http, "get", prohibido)
    antes = db.fetchval("select count(*) from off_consultas")
    assert mundo.leer(_ean())["estado"] == "no_encontrado"
    assert db.fetchval("select count(*) from off_consultas") == antes


@pytest.mark.parametrize(
    ("ean", "regla"),
    [
        ("abc", "ean_no_numerico"),
        ("", "ean_no_numerico"),
        ("12345", "ean_largo_invalido"),
        ("7790000000000", "ean_digito_verificador"),
        (_dv("200000000000"), "ean_de_balanza"),
    ],
)
def test_ean_invalido(mundo, ean, regla):
    assert _error(mundo.escanear(ean)) == (422, regla)
    assert mundo.eventos() == []


# ------------------------------------------------------------------------- sesion y limites
RUTAS = [
    ("post", "/v1/sucursales/cercanas", {"lat": 0, "lng": 0}),
    ("get", "/v1/sucursales", None),
    ("post", "/v1/sucursales/{id}/escaneos", {"ean": "7790895000997", "modo": "manual"}),
]


def _pedir(client, mundo, metodo, ruta, cuerpo, headers):
    kw = {"headers": headers}
    if cuerpo is not None:
        kw["json"] = cuerpo
    return getattr(client, metodo)(ruta.format(id=mundo.central), **kw)


@pytest.mark.parametrize(("metodo", "ruta", "cuerpo"), RUTAS)
def test_requiere_sesion(client, mundo, metodo, ruta, cuerpo):
    assert _error(_pedir(client, mundo, metodo, ruta, cuerpo, {})) == (401, "no_autenticado")


@pytest.mark.parametrize(("metodo", "ruta", "cuerpo"), RUTAS)
@pytest.mark.parametrize("clave", ["escaneos_por_minuto_usuario", "escaneos_por_minuto_ip"])
def test_limite_por_usuario_y_por_ip(client, mundo, persona, metodo, ruta, cuerpo, clave):
    otro = persona()
    db.poner_config(clave, "2")
    try:
        pedir = lambda quien: _pedir(client, mundo, metodo, ruta, cuerpo, quien.headers)  # noqa: E731
        assert [pedir(mundo.cliente).status_code for _ in range(2)] == [200, 200]
        r = pedir(mundo.cliente)
        assert _error(r) == (429, "demasiados_intentos")
        assert int(r.headers["retry-after"]) > 0
        # El cupo de usuario es de cada sesion; el de IP lo comparten
        esperado = 200 if clave == "escaneos_por_minuto_usuario" else 429
        assert pedir(otro).status_code == esperado
    finally:
        db.quitar_config(clave)


# ------------------------------------------------------------------------- privacidad
LAT, LNG = -33.918273, 18.427364
HUELLAS = ("33.918", "18.427", "918273", "427364")


def _filas():
    return tuple(
        db.fetchval(f"select count(*) from {t}")  # noqa: S608
        for t in ("escaneos", "auditoria")
    )


def _sin_huellas(texto: str):
    assert not [h for h in HUELLAS if h in texto], texto


def _registro(caplog) -> str:
    """Todo lo que se habria escrito: mensajes, argumentos y trazas."""
    formato = logging.Formatter()
    return "\n".join(formato.format(r) for r in caplog.records)


def test_cercanas_no_guarda_coordenadas(mundo, caplog):
    antes = _filas()
    with caplog.at_level(logging.DEBUG):
        r = mundo.cliente.post(
            "/v1/sucursales/cercanas", json={"lat": LAT, "lng": LNG, "precision_m": 7}
        )
    assert r.status_code == 200
    assert _filas() == antes
    _sin_huellas(_registro(caplog).replace(str(r.request.url), ""))
    assert not r.request.url.query


def _crudo(mundo, contenido: str):
    return mundo.cliente.client.post(
        "/v1/sucursales/cercanas",
        content=contenido,
        headers={**mundo.cliente.headers, "content-type": "application/json"},
    )


@pytest.mark.parametrize(
    "contenido",
    [
        f'{{"lat": {LAT}, "lng": "{LNG}x"}}',
        f'{{"lat": {LAT}}}',
        f'{{"lat": {LAT}, "lng": {LNG},}}',
        f"[{LAT}, {LNG}]",
        f'"{LAT},{LNG}"',
        f'{{"lat": {LAT * 10}, "lng": {LNG}}}',
    ],
)
def test_cercanas_mal_formada_no_vuelca_el_cuerpo(mundo, caplog, contenido):
    with caplog.at_level(logging.DEBUG):
        r = _crudo(mundo, contenido)
    assert _error(r) == (422, "dato_invalido")
    _sin_huellas(r.text)
    _sin_huellas(_registro(caplog))


@pytest.mark.parametrize(
    "falla",
    [
        RuntimeError(f"fallo con {LAT} {LNG}"),
        asyncpg.DataError(f"invalid input for query argument $1: {LAT} ({LNG})"),
        asyncpg.CheckViolationError(f"fila ({LAT}, {LNG})"),
    ],
    ids=["inesperado", "datos", "integridad"],
)
def test_cercanas_que_falla_no_vuelca_el_cuerpo(mundo, caplog, monkeypatch, falla):
    async def romper(*a, **kw):
        raise falla

    monkeypatch.setattr(escaner, "cercanas", romper)
    antes = _filas()
    # Lo que la aplicacion no atrapa lo registra uvicorn con su traza: aca tiene que romper
    monkeypatch.setattr(mundo.cliente.client._transport, "raise_server_exceptions", True)
    with caplog.at_level(logging.DEBUG):
        r = mundo.cliente.post("/v1/sucursales/cercanas", json={"lat": LAT, "lng": LNG})
    assert _error(r) == (500, "error_interno")
    referencia = r.json()["detail"]["referencia"]
    registro = _registro(caplog)
    assert referencia in registro and type(falla).__name__ in registro
    _sin_huellas(r.text)
    _sin_huellas(registro)
    assert _filas() == antes


def test_precision_infinita_no_es_error(mundo):
    r = _crudo(mundo, f'{{"lat": {mundo.lat}, "lng": {mundo.lng}, "precision_m": 1e999}}')
    assert r.status_code == 200, r.text
    assert r.json()["confiable"] is False
