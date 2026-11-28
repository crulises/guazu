"""Carga bajo demanda desde Open Food Facts: memoria, mapeo y cliente (sin red)."""

import asyncpg
import pytest

from tests import db


def test_off_consultas_existe_y_valida_ean():
    with pytest.raises(asyncpg.CheckViolationError):
        db.sql("insert into off_consultas (ean, encontrado) values ('abc', false)")
    db.sql("insert into off_consultas (ean, encontrado) values ('79997000001', false)")
    try:
        assert db.fetchval("select consultado_en from off_consultas where ean = '79997000001'")
    finally:
        db.sql("delete from off_consultas where ean = '79997000001'")
