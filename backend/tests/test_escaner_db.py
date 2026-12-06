"""Ubicacion de sucursales, ofertas y escaneos: lo que la base garantiza aunque el backend se
equivoque."""

import datetime
import uuid

import asyncpg
import pytest

from app.services import config, reglas
from tests import db

DIA = datetime.timedelta(days=1)
HOY = datetime.datetime(2026, 12, 1, tzinfo=datetime.UTC)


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
        "insert into usuarios (auth_id, alias) values ($1, 'escaner-test') returning id",
        uuid.uuid4(),
    )
    yield negocio_id, sucursal_id, producto_id, usuario_id
    db.borrar_negocio(negocio_id)
    db.borrar_usuarios([usuario_id])


def _oferta(base, desde, hasta=None, sucursal_id=None, precio=100):
    negocio_id, central, producto_id, usuario_id = base
    return db.sql(
        """
        insert into promociones
          (negocio_id, sucursal_id, producto_id, grupo_id, precio_centavos, desde, hasta,
           creado_por)
        values ($1, $2, $3, $4, $5, $6, $7, $8)
        """,
        negocio_id,
        sucursal_id or central,
        producto_id,
        uuid.uuid4(),
        precio,
        desde,
        hasta,
        usuario_id,
    )


def _escaneo(base, modo="cercania"):
    negocio_id, sucursal_id, producto_id, usuario_id = base
    return db.sql(
        """
        insert into escaneos
          (negocio_id, sucursal_id, usuario_id, ean, producto_id, precio_centavos, promocion_id,
           precision_m, modo)
        values ($1, $2, $3, '7790001000012', $4, 100, $5, 12, $6)
        """,
        negocio_id,
        sucursal_id,
        usuario_id,
        producto_id,
        uuid.uuid4(),  # sin clave foranea: la oferta pudo darse de baja
        modo,
    )


def test_ofertas_solapadas_en_la_misma_sucursal_se_rechazan(base):
    _oferta(base, HOY, HOY + 5 * DIA)
    with pytest.raises(asyncpg.ExclusionViolationError) as e:
        _oferta(base, HOY + 4 * DIA, HOY + 8 * DIA)
    assert e.value.constraint_name == "promociones_sin_solape"
    assert reglas.regla_de(e.value).codigo == "promocion_solapada"


def test_oferta_sin_fin_se_solapa_con_las_posteriores(base):
    _oferta(base, HOY)
    with pytest.raises(asyncpg.ExclusionViolationError):
        _oferta(base, HOY + 300 * DIA, HOY + 301 * DIA)


def test_misma_oferta_en_dos_sucursales_se_permite(base):
    otra = db.fetchval(
        "insert into sucursales (negocio_id, nombre) values ($1, 'Norte') returning id", base[0]
    )
    _oferta(base, HOY, HOY + DIA)
    _oferta(base, HOY, HOY + DIA, sucursal_id=otra)
    assert db.fetchval("select count(*) from promociones where producto_id = $1", base[2]) == 2


def test_ofertas_consecutivas_se_permiten(base):
    _oferta(base, HOY, HOY + DIA)
    _oferta(base, HOY + DIA, HOY + 2 * DIA)
    _oferta(base, HOY + 2 * DIA)
    assert db.fetchval("select count(*) from promociones where producto_id = $1", base[2]) == 3


@pytest.mark.parametrize("hasta", [HOY - DIA, HOY])
def test_hasta_anterior_a_desde_falla(base, hasta):
    with pytest.raises(asyncpg.CheckViolationError) as e:
        _oferta(base, HOY, hasta)
    assert reglas.regla_de(e.value).codigo == "promocion_fechas_invalidas"


def test_oferta_con_precio_cero_falla(base):
    with pytest.raises(asyncpg.CheckViolationError):
        _oferta(base, HOY, precio=0)


def test_escaneos_son_append_only(base):
    _escaneo(base)
    with pytest.raises(asyncpg.PostgresError):
        db.sql("update escaneos set modo = 'manual' where producto_id = $1", base[2])
    with pytest.raises(asyncpg.PostgresError):
        db.sql("delete from escaneos where producto_id = $1", base[2])


def test_escaneo_con_modo_desconocido_falla(base):
    with pytest.raises(asyncpg.CheckViolationError):
        _escaneo(base, modo="qr")


def test_escaneos_no_tiene_columnas_de_ubicacion():
    columnas = {
        f["column_name"]
        for f in db.fetch(
            "select column_name from information_schema.columns "
            "where table_schema = 'public' and table_name = 'escaneos'"
        )
    }
    assert columnas == {
        "id", "negocio_id", "sucursal_id", "usuario_id", "ean", "producto_id",
        "precio_centavos", "promocion_id", "precision_m", "modo", "created_at",
    }  # fmt: skip


def test_sucursal_guarda_ubicacion_y_direccion(base):
    sucursal_id = base[1]
    assert db.fetchval("select ubicacion from sucursales where id = $1", sucursal_id) is None
    db.sql(
        "update sucursales set ubicacion = st_makepoint(-57.6, -25.3)::geography, "
        "direccion = 'Palma 123' where id = $1",
        sucursal_id,
    )
    lat = db.fetchval("select st_y(ubicacion::geometry) from sucursales where id = $1", sucursal_id)
    assert lat == pytest.approx(-25.3)


def test_nombre_de_sucursal_vacio_tiene_su_regla(base):
    with pytest.raises(asyncpg.CheckViolationError) as e:
        db.sql("update sucursales set nombre = ' ' where id = $1", base[1])
    assert reglas.regla_de(e.value).codigo == "sucursal_nombre_requerido"


def test_auditoria_admite_la_entidad_promocion(base):
    db.sql(
        "insert into auditoria (negocio_id, usuario_id, rol_actuando, accion, entidad, entidad_id) "
        "values ($1, $2, 'dueno', 'promocion.crear', 'promocion', 'x')",
        base[0],
        base[3],
    )


@pytest.mark.parametrize("tabla", ["promociones", "escaneos"])
def test_otro_negocio_no_ve_las_filas(base, tabla):
    _oferta(base, HOY)
    _escaneo(base)

    async def contar(negocio_id):
        async with db.conexion() as conn, conn.transaction():
            await conn.execute("select set_config('app.negocio_id', $1, true)", str(negocio_id))
            await conn.execute("set local role guazu_app")
            return await conn.fetchval(f"select count(*) from {tabla}")  # noqa: S608

    assert db.correr(contar(base[0])) == 1
    assert db.correr(contar(uuid.uuid4())) == 0


@pytest.mark.parametrize(
    ("codigo", "status"),
    [
        ("sucursal_no_disponible", 404),
        ("sucursal_ubicacion_invalida", 422),
        ("sucursal_nombre_requerido", 422),
        ("promocion_solapada", 409),
        ("promocion_fechas_invalidas", 422),
        ("promocion_sin_sucursales", 422),
        ("promocion_inexistente", 404),
    ],
)
def test_reglas_nuevas(codigo, status):
    assert reglas.REGLAS[codigo].status == status


@pytest.mark.parametrize(
    ("clave", "valor"),
    [
        ("ubicacion_radio_m", 50),
        ("ubicacion_ampliacion_max_m", 150),
        ("ubicacion_precision_max_m", 150),
        ("escaneos_por_minuto_ip", 60),
        ("escaneos_por_minuto_usuario", 30),
    ],
)
def test_config_por_defecto(clave, valor):
    assert config.DEFAULTS[clave] == valor
