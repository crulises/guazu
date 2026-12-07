# Escáner del cliente, backend Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Backend del hito #11: sucursales con ubicación, ofertas por sucursal, sucursales cercanas y lectura de precio por EAN que registra cada escaneo, con límites contra el abuso.

**Architecture:** Una migración SQL (columnas en `sucursales`, tablas `promociones` y `escaneos`). Administración con permisos de negocio en `api/sucursales.py` y `api/promociones.py`; lectura para cualquier sesión en `api/escaner.py` con la lógica en `services/escaner.py`. El precio promocional se resuelve al leer.

**Tech Stack:** Postgres con PostGIS y `btree_gist`, FastAPI, asyncpg, pytest contra Postgres real (puerto 55322).

**Spec:** `docs/superpowers/specs/2026-12-05-escaner-cliente-design.md`. La app Cliente tiene plan propio, después de este.

## Global Constraints

- Sin emojis ni em/en dashes en nada de lo escrito.
- **Ninguna latitud, longitud ni distancia de un cliente se escribe en la base, en logs ni en URL.** Las coordenadas llegan solo en el cuerpo de `POST /v1/sucursales/cercanas`.
- Dinero en centavos (`bigint`). La lectura pública nunca devuelve costo, margen ni stock.
- `negocio_id` en toda tabla de datos, claves compuestas, RLS y grants como `20261130000001_stock.sql`. Lo de un negocio corre en `tx_negocio`; el listado público de sucursales consulta solo columnas públicas.
- Migración `supabase/migrations/20261205000001_escaner.sql`, SQL plano. `make migrate`; nunca `supabase db reset`.
- `escaneos` es append-only con `exigir_escritura_habilitada('historial')`.
- Toda constraint o validación nueva trae su regla en `services/reglas.py`; el escáner público no dispara consultas a Open Food Facts.
- Config con estos valores por defecto: `ubicacion_radio_m` 50, `ubicacion_ampliacion_max_m` 150, `ubicacion_precision_max_m` 150, `escaneos_por_minuto_ip` 60, `escaneos_por_minuto_usuario` 30.
- Auditoría de altas y cambios de sucursales y ofertas. Permisos: `sucursales.gestionar` y `precios.editar`.
- `zsh -ic 'make test-backend lint-backend'` desde la raíz. Rama `feat/11-escaner-cliente`; PR con `Refs #11`.
- Commits terminan con `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`; el PR, con `Generated with Claude Code (https://claude.com/claude-code)` en texto plano.

## Review Focus

- Dos sucursales pegadas: `cercanas` devuelve ambas, la más cercana primero.
- Precisión enorme o ausente: nunca amplía más de 150 m; sobre el máximo devuelve `confiable: false`.
- Oferta que empieza o termina: el escaneo siguiente cambia solo, sin recalcular.
- Oferta más cara que el precio vigente (el precio bajó después): se muestra el vigente.
- UPC-A de 12 dígitos escaneado contra un producto guardado como EAN-13: lo encuentra.
- Sucursal inactiva o sin ubicación: no se lista y escanear en ella da `sucursal_no_disponible`.
- Producto inactivo, ausente o sin precio: respuesta clara y evento registrado, no un 500.

---

### Task 1: Migración, reglas y config

**Files:**
- Create: `supabase/migrations/20261205000001_escaner.sql`
- Modify: `backend/app/services/reglas.py`, `backend/app/services/config.py`, `backend/tests/db.py`
- Test: `backend/tests/test_escaner_db.py`

**Interfaces:**
- Produces: `sucursales.ubicacion geography(point, 4326)` (admite null, índice GiST) y `sucursales.direccion text`.
- Produces: `promociones(id, negocio_id, sucursal_id, producto_id, grupo_id uuid, precio_centavos bigint > 0, desde timestamptz not null, hasta timestamptz null > desde, creado_por, created_at)` con exclusión `promociones_sin_solape` sobre `(sucursal_id, producto_id, tstzrange(desde, hasta))`.
- Produces: `escaneos(id, negocio_id, sucursal_id, usuario_id, ean, producto_id null, precio_centavos null, promocion_id null, precision_m integer null, modo text in ('cercania','manual','ultima','unica'), created_at)`, índice `(usuario_id, created_at desc)`. `promocion_id` sin clave foránea, para que dar de baja una oferta no toque el historial.
- Produces: reglas `sucursal_no_disponible`, `sucursal_ubicacion_invalida`, `sucursal_nombre_requerido`, `promocion_solapada`, `promocion_fechas_invalidas`, `promocion_sin_sucursales`, `promocion_inexistente`; entidad de auditoría `promocion`; las claves de config listadas.

- [ ] **Step 1: Tests**: `test_ofertas_solapadas_en_la_misma_sucursal_se_rechazan`, `test_misma_oferta_en_dos_sucursales_se_permite`, `test_ofertas_consecutivas_se_permiten`, `test_hasta_anterior_a_desde_falla`, `test_escaneos_son_append_only`, `test_escaneos_no_tiene_columnas_de_ubicacion` (consulta `information_schema.columns`: ninguna `lat`, `lng`, `ubicacion`, `distancia`).
- [ ] **Step 2: Correr** y ver que fallan.
- [ ] **Step 3: Migración**, con `create extension if not exists btree_gist`, RLS, grants (`select, insert` en `escaneos`; `select, insert, update, delete` en `promociones`) y `auditoria_entidad_check` ampliada.
- [ ] **Step 4: Reglas** (`promociones_sin_solape -> promocion_solapada`), config y limpieza de tests (`escaneos` y `promociones` antes de `productos`).
- [ ] **Step 5: Verificar** `make migrate` y `make test-backend lint-backend` en verde.
- [ ] **Step 6: Commit** `feat: ubicacion de sucursales, ofertas y escaneos en la base (#11)`.

---

### Task 2: Administración de sucursales y ofertas

**Files:**
- Create: `backend/app/api/sucursales.py`, `backend/app/api/promociones.py`
- Modify: `backend/app/api/v1.py`
- Test: `backend/tests/test_sucursales.py`, `backend/tests/test_promociones.py`

**Interfaces:**
- Consumes: Task 1.
- Produces: `GET|POST /v1/negocios/{negocio_id}/sucursales`, `PATCH .../sucursales/{id}` con `{nombre, lat, lng, direccion?, activa?}`; el alta exige `lat` (-90 a 90) y `lng` (-180 a 180); en la edición van juntos. Respuesta con `completa: bool`. Leer: `negocio.ver`; escribir: `sucursales.gestionar`.
- Produces: `POST /v1/negocios/{negocio_id}/promociones` con `{producto_id, precio_centavos, desde?, hasta?, sucursal_ids: list | null, todas: bool}` (una fila por sucursal, mismo `grupo_id`, todo o nada); `GET .../promociones?producto_id=&vigentes=`; `DELETE .../promociones/{id}` (una sucursal). Escribir: `precios.editar`; leer: `productos.ver`.

- [ ] **Step 1: Tests**: `test_alta_de_sucursal_exige_ubicacion`, `test_coordenadas_fuera_de_rango`, `test_editar_ubicacion_de_la_sucursal_existente`, `test_cajero_no_gestiona_sucursales`, `test_oferta_en_una_sucursal`, `test_oferta_en_todas`, `test_sucursal_creada_despues_no_hereda`, `test_solape_en_una_rechaza_el_grupo_entero`, `test_oferta_sin_sucursales`, `test_sucursal_o_producto_ajeno`, `test_baja_de_oferta`, `test_auditoria_de_sucursal_y_oferta`.
- [ ] **Step 2: Correr** y ver que fallan.
- [ ] **Step 3: Implementar** los dos routers según los patrones de `api/productos.py`; `desde` ausente es ahora.
- [ ] **Step 4: Verificar** suite y lint.
- [ ] **Step 5: Commit** `feat: administrar sucursales con ubicacion y ofertas por sucursal (#11)`.

---

### Task 3: Lectura del escáner y documentación

**Files:**
- Create: `backend/app/services/escaner.py`, `backend/app/api/escaner.py`
- Modify: `backend/app/api/v1.py`; `docs/01-producto-vision.md`, `docs/02-spec-tecnico.md` (D34 y §Cómo sabe el escáner), `docs/04-preguntas-y-decisiones.md` (D34 reemplazada: punto y radio; ubicación no guardada; ofertas por sucursal), `docs/05-futuros-features.md` (polígonos en el alta del local), `docs/08-plan-v0.1.0.md` (Corte 6)
- Test: `backend/tests/test_escaner.py`

**Interfaces:**
- Consumes: Tasks 1 y 2; `current_user` (sirve la sesión anónima), `services/ean.candidatos`, `services/ratelimit.limitar` e `ip_cliente`, `config.leer`.
- Produces: `SucursalPublica {id, negocio_id, negocio, nombre, direccion}`.
- Produces: `POST /v1/sucursales/cercanas` `{lat, lng, precision_m?}` devuelve `{confiable: bool, sucursales: [SucursalPublica + distancia_m], unica: SucursalPublica | null}`. `unica` se completa cuando hay una sola sucursal completa en todo el sistema. Radio efectivo = `radio + min(precision_m or 0, ampliacion_max)`; `precision_m > precision_max` o lista vacía da `confiable: false`.
- Produces: `GET /v1/sucursales` devuelve `{sucursales: [SucursalPublica], ultima_id: uuid | null}` (la del último escaneo del usuario, si sigue completa).
- Produces: `POST /v1/sucursales/{sucursal_id}/escaneos` `{ean, modo, precision_m?}` devuelve `{estado: 'ok'|'sin_precio'|'no_encontrado', ean, nombre, marca, imagen_url, precio_centavos, precio_lista_centavos, oferta_hasta, sucursal: SucursalPublica}`. `precio_centavos` es la oferta vigente si es menor que el vigente (o si no hay vigente); entonces `precio_lista_centavos` es el vigente. Registra siempre un escaneo.

- [ ] **Step 1: Tests**: `test_cercanas_ordena_por_distancia`, `test_fuera_de_radio_no_es_confiable`, `test_precision_amplia_hasta_el_tope`, `test_precision_peor_que_el_maximo`, `test_radio_configurable`, `test_sucursal_unica_se_informa`, `test_incompleta_o_inactiva_no_se_lista`, `test_listado_marca_la_ultima_escaneada`, `test_escaneo_devuelve_precio_sin_costo` (la respuesta no tiene claves de costo, margen ni stock), `test_cambio_de_precio_se_ve_en_el_escaneo_siguiente`, `test_oferta_vigente_futura_y_vencida`, `test_oferta_de_otra_sucursal_no_aplica`, `test_oferta_mas_cara_no_aplica`, `test_upca_encuentra_ean13`, `test_no_encontrado_y_sin_precio_registran_escaneo`, `test_escanear_en_sucursal_no_disponible`, `test_ean_invalido`, `test_requiere_sesion`, `test_limite_por_usuario_y_por_ip`, `test_cercanas_no_guarda_coordenadas` (ninguna fila nueva en `escaneos` ni `auditoria`).
- [ ] **Step 2: Correr** y ver que fallan.
- [ ] **Step 3: Implementar.** Distancia con `st_dwithin` y `st_distance` como `almacenero` (`/locales/cerca`), máximo 20. El escaneo resuelve `negocio_id` desde la sucursal y corre en `tx_negocio`.
- [ ] **Step 4: Verificar** suite y lint.
- [ ] **Step 5: Docs** listados.
- [ ] **Step 6: Commit** `feat: sucursales cercanas y lectura de precio con registro de escaneos (#11)` y abrir el PR con `Refs #11`.
