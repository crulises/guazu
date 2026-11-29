# Carga bajo demanda desde OFF y alta con datos mínimos (diseño corto)

Hito #8, segunda parte. Cambio chico, aprobado en conversación el 2026-11-28.

## Para qué
Que el dueño escanee un EAN que no está en el catálogo (SEPA ni OFF Argentina) y el sistema lo
busque solo en Open Food Facts, sin cargar OFF entero (Supabase gratis: 500 MB). Que cargar sea
rápido: solo lo importante, y el producto ya es usable aunque esté incompleto.

## Objetivos
- Alta con EAN y nombre como únicos datos obligatorios (como almacenero). Marca, tamaño con su
  unidad, pack (2 o más) y presentación son opcionales; lo desconocido queda vacío, nunca inventado.
- Un producto `parcial` se usa y se enriquece después (renormalizar completa vacíos; el negocio
  corrige a mano). Solo `descartado` no se muestra.
- La consulta a OFF nunca bloquea: si falla, no responde o no tiene el EAN, se cae al alta mínima.

## No objetivos
Cargar OFF en bloque, copiar imágenes (se enlazan, CC-BY-SA), pantallas de la app (#11).

## Restricciones
- API gratuita con tope de 15 consultas por minuto por IP: limitador global por debajo del tope
  y memoria de los EAN que OFF no tiene (no repetir la consulta).
- `User-Agent` genérico y configurable, sin datos personales (nota en `docs/revisar/off-bajo-demanda.md`).
- El backend no importa del ETL: la calidad se calcula con `calidad.evaluar`; el normalizador
  completo corre en el próximo `catalogo-renormalizar`.

## Enfoques
1. **Consulta síncrona con timeout corto dentro del alta** (elegido): simple, el dueño ve el
   resultado enseguida; se degrada solo al alta mínima.
2. Cola en segundo plano que enriquece después: más piezas, sin ventaja con un negocio.
3. Solo ETL en bloque: no entra en el plan gratuito.

## Diseño
- `services/off.py`: cliente `httpx` (timeout 3 s), limitador global configurable
  (`off_consultas_por_minuto`, 10) y `off_user_agent`. Mapea OFF a nombre, marca (primera),
  tamaño con `parsear`, imagen enlazada.
- Tabla `off_consultas (ean, encontrado, consultado_en)`: no se repite una consulta fallida
  dentro de `off_reintento_dias` (7).
- Lo hallado se guarda en `producto_fuentes` (crudo) y en `catalogo_global` con `origen='off'`,
  con calidad calculada; así lo aprovechan todos los negocios.
- `GET /v1/negocios/{id}/catalogo/{ean}` (permiso `productos.editar`) devuelve el producto del
  catálogo y, si no está, lo trae de OFF; `POST /productos` hace lo mismo antes de pedir el nombre.
  El escáner público del cliente **no** dispara consultas a OFF (cualquiera podría gastar el tope).
  Todo error de OFF se traga y se registra.
- Los tests no tocan la red: el cliente se reemplaza por uno falso.

## Para el que construye
Nombres exactos de config y de columnas, y los casos borde del mapeo de OFF.
