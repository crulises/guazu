from fastapi import APIRouter

from app.api import (
    admin,
    admin_catalogo,
    auth,
    avisos,
    catalogo,
    escaner,
    me,
    negocios,
    productos,
    promociones,
    salud,
    stock,
    sucursales,
)

router = APIRouter(prefix="/v1")
router.include_router(salud.router)
router.include_router(auth.router)
router.include_router(me.router)
router.include_router(negocios.router)
router.include_router(productos.router)
router.include_router(promociones.router)
router.include_router(stock.router)
router.include_router(sucursales.router)
router.include_router(admin.router)
router.include_router(admin_catalogo.router)
router.include_router(catalogo.router)
router.include_router(escaner.router)
router.include_router(avisos.router)
