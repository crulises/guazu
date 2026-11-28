# Carga bajo demanda desde OFF Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Si un EAN no está en `catalogo_global`, el backend lo busca en Open Food Facts, lo guarda y el alta del negocio lo usa; si OFF falla, el alta sigue pidiendo solo EAN y nombre.

**Architecture:** `services/off.py` (mapeo puro, cliente `httpx`, limitador global, memoria de EAN no encontrados) escribe en `producto_fuentes` y `catalogo_global` (`origen='off'`) y calcula calidad con `calidad.recalcular`. `productos.crear_producto` y un endpoint nuevo por negocio lo llaman. Nunca lanza: devuelve `None`.

**Tech Stack:** FastAPI, asyncpg, httpx (`MockTransport` en tests), Postgres local real.

**Spec:** `docs/superpowers/specs/2026-11-28-off-bajo-demanda-design.md`

## Global Constraints

- Sin emojis ni rayas largas en nada de lo que se escribe. Dinero no interviene.
- Todo constraint o validación nueva trae su regla en `app/services/reglas.py`.
- El backend no importa de `etl/`. Los tests no usan la red.
- `User-Agent` genérico (config `off_user_agent`, default `Guazu/0.1`), sin datos personales.
- Solo EAN y nombre son obligatorios en el alta; lo desconocido queda vacío, nunca inventado.
- Config nueva: `off_consultas_por_minuto` = 10, `off_reintento_dias` = 7, `off_timeout_s` = 3, `off_user_agent`.

## Review Focus

- OFF devuelve `status: 0` o un producto sin nombre: se registra como no encontrado y el alta pide el nombre.
- OFF tarda, devuelve 429/500 o JSON roto: no se registra como "no encontrado" (es transitorio) y el alta sigue.
- `quantity` raro ("6 x 330 ml", "mucho", "1 unidad"): el tamaño queda vacío, no se inventa.
- El mismo EAN pedido dos veces seguidas: una sola consulta a OFF.
- Dos negocios dan de alta el mismo EAN a la vez: no rompe por clave duplicada en `catalogo_global`.

---

### Task 1: Config, regla y tabla de memoria

**Files:**
- Create: `supabase/migrations/20261129000001_off_consultas.sql`
- Modify: `backend/app/services/config.py` (DEFAULTS)
- Test: `backend/tests/test_off.py`

**Interfaces:**
- Produces: tabla `off_consultas (ean text primary key check (ean ~ '^[0-9]{8,14}$'), encontrado boolean not null, consultado_en timestamptz not null default now())`; config defaults arriba.

- [ ] **Step 1: Write the failing test** `test_off_consultas_existe_y_valida_ean` en `tests/test_off.py`: insertar `('abc', false)` con `db.sql` falla; un EAN válido funciona y se borra al final.
- [ ] **Step 2: Run** `cd backend && .venv/bin/python -m pytest tests/test_off.py -v`. Expected: FAIL (tabla inexistente).
- [ ] **Step 3: Write the migration** (tabla sin RLS ni grants: la usa solo el backend con su rol de servicio) y aplicar con `supabase migration up`. Agregar a `DEFAULTS` las cuatro claves con los valores de Global Constraints.
- [ ] **Step 4: Run** el test. Expected: PASS.
- [ ] **Step 5: Commit** `feat: memoria de consultas a OFF y config (#8)`.

### Task 2: Mapeo y cliente de OFF

**Files:**
- Create: `backend/app/services/off.py`
- Test: `backend/tests/test_off.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class ProductoOff: ean: str; nombre: str; marca: str | None; tamano_valor: Decimal | None; tamano_unidad: str | None; imagen_url: str | None; crudo: dict`
  - `def mapear(ean: str, payload: dict) -> ProductoOff | None`: `None` si `status != 1` o no hay nombre. Nombre: `product_name_es`, si no `product_name`, si no `generic_name` (recortado). Marca: primer elemento de `brands` separado por coma. Tamaño de `quantity` solo si coincide con `^\s*(\d+(?:[.,]\d+)?)\s*(g|gr|kg|ml|cl|l|lt)\s*$` (case-insensitive): `gr`->`g`, `lt`->`l`, `cl`->`ml` (x10). Cualquier otra forma: tamaño `None`. Imagen: `image_front_url`.
  - `async def consultar(ean: str, *, user_agent: str, timeout: float, transport: httpx.AsyncBaseTransport | None = None) -> dict | None`: GET `https://world.openfoodfacts.org/api/v2/product/{ean}.json` con `fields=code,product_name,product_name_es,generic_name,brands,quantity,image_front_url`; devuelve el JSON o `None` ante cualquier excepción, timeout o status distinto de 200 (404 de OFF con `status:0` en el cuerpo se devuelve tal cual).

- [ ] **Step 1: Write failing tests** (tabla parametrizada sobre `mapear`): `{"status":1,"product":{"product_name":"Aceite","brands":"Cocinero,Molinos","quantity":"900 ml"}}` -> nombre `Aceite`, marca `Cocinero`, `(900, "ml")`; `"0,9 L"` -> `(0.9, "l")`; `"75 cl"` -> `(750, "ml")`; `"6 x 330 ml"`, `"mucho"`, `"1 unidad"` -> tamaño `None`; `status: 0` -> `None`; producto sin nombre -> `None`; nombre solo en `product_name_es` gana. Para `consultar`, con `httpx.MockTransport`: 200 con JSON -> dict; 500 -> `None`; excepción de red -> `None`; JSON inválido -> `None`; el pedido lleva el `User-Agent` dado.
- [ ] **Step 2: Run** `pytest tests/test_off.py -v`. Expected: FAIL (módulo inexistente).
- [ ] **Step 3: Implement** `off.py` con las firmas de Interfaces. `mapear` es pura; `consultar` usa `httpx.AsyncClient(transport=transport)`.
- [ ] **Step 4: Run** los tests. Expected: PASS.
- [ ] **Step 5: Commit** `feat: mapeo y cliente de Open Food Facts (#8)`.

### Task 3: Traer, guardar y recordar

**Files:**
- Modify: `backend/app/services/off.py`
- Test: `backend/tests/test_off.py`

**Interfaces:**
- Consumes: `mapear`, `consultar`, `limitador.intentar` (`app/services/ratelimit.py`), `calidad.recalcular(conn, producto_id=...)`, `config.leer`.
- Produces: `async def traer(pool: asyncpg.Pool, ean: str, *, transport: httpx.AsyncBaseTransport | None = None) -> asyncpg.Record | None` que devuelve la fila de `catalogo_global` (`id, ean, nombre, marca, tamano_valor, tamano_unidad, imagen_url, origen`) o `None`. Nunca lanza.

Orden: (1) si `off_consultas` tiene ese EAN consultado hace menos de `off_reintento_dias`: devolver la fila de `catalogo_global` si existe, si no `None`; (2) `limitador.intentar("off", off_consultas_por_minuto, 60)` no `None` -> `None` sin registrar; (3) `consultar`; `None` -> `None` sin registrar; (4) `mapear`; `None` -> registrar `encontrado=false` y `None`; (5) en una transacción: upsert de `producto_fuentes (ean, 'off', crudo)`, `insert into catalogo_global (ean, nombre, marca, tamano_valor, tamano_unidad, imagen_url, origen) ... 'off' on conflict (ean) do nothing`, `calidad.recalcular`, registrar `encontrado=true`; devolver la fila.

- [ ] **Step 1: Write failing tests** con `MockTransport` que cuenta pedidos: (a) EAN de OFF nuevo -> fila en `catalogo_global` con `origen='off'`, `estado_calidad` no nulo, crudo en `producto_fuentes`, un pedido; (b) segunda llamada -> mismo resultado, sin segundo pedido; (c) `status:0` -> `None`, `off_consultas.encontrado = false`, segunda llamada no consulta; (d) 500 -> `None` y no queda fila en `off_consultas`; (e) con `off_consultas_por_minuto = 1` (vía `db.poner_config`) la segunda consulta de otro EAN no sale a la red; (f) dos `traer` concurrentes del mismo EAN (`asyncio.gather`) no lanzan y dejan una sola fila. Limpiar `catalogo_global`, `producto_fuentes` y `off_consultas` de los EAN de prueba (prefijo `79997`).
- [ ] **Step 2: Run** `pytest tests/test_off.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** `traer` con el orden de arriba; envolver todo en `try/except Exception` que registra en el log y devuelve `None`.
- [ ] **Step 4: Run** los tests. Expected: PASS.
- [ ] **Step 5: Commit** `feat: traer productos de OFF bajo demanda con limite y memoria (#8)`.

### Task 4: Usarlo en el alta y en un endpoint por negocio

**Files:**
- Modify: `backend/app/services/productos.py` (`catalogo_por_ean`, `crear_producto`), `backend/app/api/productos.py`
- Test: `backend/tests/test_productos.py`

**Interfaces:**
- Consumes: `off.traer(pool, ean)`.
- Produces: `GET /v1/negocios/{negocio_id}/catalogo/{ean}` (permiso `productos.editar`) -> `{ean, nombre, marca, tamano_valor, tamano_unidad, imagen_url, origen, de_off: bool}`; 404 `producto_no_encontrado` si no está ni en OFF. `crear_producto` recibe un parámetro nuevo `traer_de_off: Callable[[str], Awaitable[Record | None]] | None` y lo usa solo cuando el catálogo no lo tiene y no se dio `nombre`.

- [ ] **Step 1: Write failing tests** reemplazando `app.services.off.traer` con `monkeypatch`: (a) alta sin nombre de un EAN que solo OFF tiene -> 201 con nombre y marca de OFF, `del_catalogo` true; (b) OFF devuelve `None` -> 422 `producto_requiere_nombre` (como hoy); (c) con `nombre` dado no se llama a OFF; (d) `GET .../catalogo/{ean}` devuelve `de_off=true` cuando vino de OFF, 404 cuando no, 403 para el cajero; (e) el escáner público `GET /v1/catalogo/ean/{ean}` no llama a OFF.
- [ ] **Step 2: Run** `pytest tests/test_productos.py -v -k off`. Expected: FAIL.
- [ ] **Step 3: Implement** el parámetro en `crear_producto` y el endpoint en `app/api/productos.py`; la llamada a OFF va **fuera** de `tx_negocio` (red lenta no debe tener una transacción abierta): el endpoint de alta llama a `off.traer` antes de abrir la transacción solo si falta el nombre y el catálogo no lo tiene.
- [ ] **Step 4: Run** `make test-backend` desde la raíz (`zsh -ic`). Expected: todo pasa.
- [ ] **Step 5: Commit** `feat: alta de productos con datos de OFF si el catalogo no lo tiene (#8)`.

### Task 5: Docs, verificación y PR

**Files:**
- Modify: `docs/07-catalogo.md` (sacar "no implementada" de §Pendiente y describir la carga bajo demanda), `docs/08-plan-v0.1.0.md`, `docs/02-spec-tecnico.md` (una línea)
- Test: ninguno nuevo

- [ ] **Step 1:** Actualizar los docs; revisar que no haya rayas largas ni emojis (`git diff | grep -nP "[\x{2013}\x{2014}]"`).
- [ ] **Step 2:** `zsh -ic 'make test-backend lint-backend'`. Expected: todo en verde.
- [ ] **Step 3:** Con `catalogo-renormalizar` en simulacro (`make catalogo-renormalizar`) comprobar que una fila `origen='off'` creada por esta vía se procesa sin error.
- [ ] **Step 4: Commit y PR** `feat: carga bajo demanda desde OFF y alta con datos minimos (#8)` con `Refs #8`, atribución en texto plano.

## Self-review

- Cobertura: alta mínima (T4), OFF con tope y memoria (T1 a T3), no bloquear (T2 y T3), solo negocio dispara OFF (T4), nota a revisar y docs (T5).
- Tipos: `traer` devuelve `Record | None` en T3 y T4 lo consume igual; config con los mismos nombres en T1 y T3.
- Proporción: sin cuerpos de funciones; cada paso dice firma, valores y comando.
