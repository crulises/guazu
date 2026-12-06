"""Escáner del cliente (`/v1/sucursales`): lectura para cualquier sesión, incluida la anónima,
con cupo por IP y por usuario.

La ubicación del cliente llega solo en el cuerpo de `POST /cercanas`: nunca en la URL, y no se
escribe en la base ni en logs. Por eso estas rutas atrapan sus propias fallas (`RutaSinRastro`):
el mensaje de una excepción puede repetir los datos del pedido.
"""

import logging
import traceback
import uuid
from collections.abc import Callable, Coroutine
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field

from app.auth import Usuario, current_user
from app.db import get_pool
from app.services import config, escaner
from app.services.ratelimit import ip_cliente, limitar
from app.services.reglas import ReglaError

log = logging.getLogger("guazu")


class RutaSinRastro(APIRoute):
    """Una falla inesperada se registra con su tipo y dónde ocurrió, sin el mensaje, y responde
    `error_interno`. Si siguiera de largo, el manejador general y el servidor la escribirían
    entera."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original = super().get_route_handler()

        async def manejar(request: Request) -> Response:
            try:
                return await original(request)
            except (ReglaError, RequestValidationError, HTTPException):
                raise
            except Exception as exc:
                referencia = uuid.uuid4().hex[:8]
                log.error(
                    "error interno %s en %s %s: %s\n%s",
                    referencia,
                    request.method,
                    request.url.path,
                    type(exc).__name__,
                    "".join(traceback.format_tb(exc.__traceback__)),
                )
                raise ReglaError("error_interno", referencia=referencia) from None

        return manejar


router = APIRouter(prefix="/sucursales", tags=["escaner"], route_class=RutaSinRastro)


def con_cupo(ruta: str) -> Callable[..., Coroutine[Any, Any, Usuario]]:
    """La sesión, si todavía le queda cupo en esa ruta a su IP y a su usuario."""

    async def dependencia(
        request: Request,
        user: Usuario = Depends(current_user),
        pool: asyncpg.Pool = Depends(get_pool),
    ) -> Usuario:
        for clave, quien in (("ip", ip_cliente(request)), ("usuario", user.id)):
            limite = int(await config.leer(pool, f"escaneos_por_minuto_{clave}"))
            limitar(f"{ruta}:{clave}:{quien}", limite, 60)
        return user

    return dependencia


class SucursalPublica(BaseModel):
    id: UUID
    negocio_id: UUID
    negocio: str
    nombre: str
    direccion: str | None


class SucursalCercana(SucursalPublica):
    distancia_m: int


class PosicionIn(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    precision_m: float | None = Field(default=None, ge=0)


class CercanasOut(BaseModel):
    confiable: bool
    sucursales: list[SucursalCercana]
    unica: SucursalPublica | None


class ListadoOut(BaseModel):
    sucursales: list[SucursalPublica]
    ultima_id: UUID | None


class EscaneoIn(BaseModel):
    ean: str = Field(max_length=32)
    # Cómo se eligió la sucursal
    modo: Literal["cercania", "manual", "ultima", "unica"]
    precision_m: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class EscaneoOut(BaseModel):
    estado: Literal["ok", "sin_precio", "no_encontrado"]
    ean: str
    nombre: str | None
    marca: str | None
    imagen_url: str | None
    precio_centavos: int | None
    # Solo cuando `precio_centavos` es una oferta: el precio sin ella, si lo hay
    precio_lista_centavos: int | None
    oferta_hasta: datetime | None
    sucursal: SucursalPublica


@router.post("/cercanas", response_model=CercanasOut)
async def cercanas(
    body: PosicionIn,
    _: Usuario = Depends(con_cupo("cercanas")),
    pool: asyncpg.Pool = Depends(get_pool),
) -> dict[str, Any]:
    """Es un `POST` para que las coordenadas no queden en los registros de acceso."""
    return await escaner.cercanas(pool, body.lat, body.lng, body.precision_m)


@router.get("", response_model=ListadoOut)
async def listar(
    user: Usuario = Depends(con_cupo("sucursales")),
    pool: asyncpg.Pool = Depends(get_pool),
) -> dict[str, Any]:
    return await escaner.listado(pool, user.id)


@router.post("/{sucursal_id}/escaneos", response_model=EscaneoOut)
async def escanear(
    sucursal_id: UUID,
    body: EscaneoIn,
    user: Usuario = Depends(con_cupo("escaneos")),
    pool: asyncpg.Pool = Depends(get_pool),
) -> dict[str, Any]:
    """Devuelve el precio vigente en la sucursal y registra el escaneo."""
    return await escaner.escanear(
        pool,
        usuario_id=user.id,
        sucursal_id=sucursal_id,
        crudo=body.ean,
        modo=body.modo,
        precision_m=body.precision_m,
    )
