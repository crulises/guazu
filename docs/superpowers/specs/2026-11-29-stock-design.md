# Stock: movimientos, lotes y vencimiento (diseño del hito #9, parte backend)

Estado: borrador para aprobar. Alcance: backend y migración. La app Negocio (ingreso en bucle,
ajuste, merma, conteo, indicador de vencimientos) va después sobre estos endpoints.

## Por qué

El stock de cada producto y sucursal tiene que ser exactamente la suma de sus movimientos, con
lotes y vencimiento solo donde hacen falta, y ninguna operación simultánea puede dejarlo mal.
Sobre esto se apoyan después las ventas (v0.2), el lote de operaciones (#10) y los avisos de
vencimiento.

## Objetivos

- Libro de movimientos append-only; el saldo se materializa por trigger.
- Lotes opcionales con vencimiento; salida FEFO.
- El saldo nunca baja de cero, ni con operaciones concurrentes.
- Auditoría de toda acción de stock y permisos `stock.ver` / `stock.ajustar`.

## No objetivos

- Ventas, reservas y liberaciones (tipos `venta`, `reserva`, `liberacion`): v0.2.
- Productos al peso (cantidades fraccionarias) y códigos propios.
- Alertas de stock bajo y promociones por vencimiento.
- Pantallas de la app Negocio.

## Decisiones

Decididas por el usuario:

- **El stock no puede quedar en negativo** (bloquear, con tope). Una salida mayor al saldo se
  rechaza.

Mis decisiones (a corregir):

- **El tope** es un máximo de unidades por movimiento, para frenar errores de tipeo (por ejemplo
  un código leído como cantidad). Clave de config `stock_tope_movimiento` (por defecto 100000).
  Se interpretó así «con tope»; si se quería otra cosa, se cambia.
- **Cantidades enteras** (unidades). Los productos al peso (carnicería y similares) se
  estudian más adelante: cada comercio los trata distinto, así que no se decide ahora.
- **Un lote es (producto, sucursal, vence_el).** Es una agrupación interna para aplicar FEFO,
  no el número de lote del fabricante. Ingresar con la misma fecha suma al lote existente.
  `lotes.codigo` (texto, opcional) guarda el número de lote impreso en el envase, solo
  informativo (por ejemplo para un retiro del producto por el fabricante); no forma parte de la
  clave. Si se ingresan dos lotes del fabricante con la misma fecha, quedan juntos y se guarda
  el primer código. Si hace falta separarlos, se revisa después.
- **`productos.controla_vencimiento`** (boolean, por defecto falso) se agrega por migración. Un
  ingreso a un producto que lo controla exige `vence_el`; a uno que no, lo rechaza.
- **Tipos implementados:** `compra`, `ajuste`, `merma`, `devolucion`, `consumo_personal`,
  `retiro_sin_pago`. Los otros tres quedan en la restricción de la tabla pero sin endpoint.
- **Conteo:** se manda lo contado y el backend registra un `ajuste` por la diferencia contra el
  saldo del momento.
- **Salida de un producto con lotes sin indicar lote:** se reparte por FEFO entre los lotes
  (los que vencen antes primero, los sin vencimiento al final). Si indica lote, sale de ese.
- **Producto que pasa a controlar vencimiento con stock sin lote:** ese saldo sin lote se conserva
  y sale al final del orden FEFO.

## Enfoques considerados

1. **Saldo en tabla propia con check y trigger (elegido).** `stock_saldos` por (producto,
   sucursal, lote), con `check (cantidad >= 0)`. Un trigger sobre `movimientos_stock` suma al
   saldo en la misma transacción; el bloqueo de fila de Postgres serializa a los concurrentes y
   el check rechaza el que dejaría negativo. La integridad vive en la base (regla del repo).
2. **Bloqueo en el backend** (`select for update` o advisory lock antes de insertar). Funciona,
   pero la garantía depende de que todo camino de código lo haga.
3. **Sumar al leer, sin saldo materializado.** Simple, pero lento con historial grande y no da
   forma de impedir el negativo sin bloqueo igual.

## Modelo

- `lotes(id, negocio_id, sucursal_id, producto_id, vence_el date not null, created_at)`, único
  por (producto, sucursal, vence_el). Claves compuestas con `negocio_id` como el resto.
- `movimientos_stock(id, negocio_id, sucursal_id, producto_id, lote_id null, tipo, cantidad
  (con signo, distinto de 0), referencia, usuario_id, rol, created_at clock_timestamp)`.
  Append-only con el trigger `exigir_escritura_habilitada('historial')`. Check de coherencia
  tipo/signo: `compra` y `devolucion` suman; `merma`, `consumo_personal` y `retiro_sin_pago`
  restan; `ajuste` con cualquier signo.
- `stock_saldos(negocio_id, sucursal_id, producto_id, lote_id null, cantidad bigint check >= 0)`;
  clave única que trata el lote nulo como un valor (índice con `coalesce`).
- RLS por `negocio_id` y grants como las demás tablas. Auditoría: nueva entidad `stock`.

## API (`/v1/negocios/{id}/...`, con `?sucursal_id=`)

- `GET /stock` (stock.ver): saldo por producto; con detalle de lotes. No expone costos.
- `POST /stock/ingresos` (stock.ajustar): producto, cantidad > 0, `vence_el` si corresponde,
  tipo `compra` o `devolucion`.
- `POST /stock/salidas` (stock.ajustar): `merma`, `consumo_personal`, `retiro_sin_pago` o
  `ajuste` negativo; lote opcional, FEFO si no.
- `POST /stock/conteos` (stock.ajustar): producto, cantidad contada, lote opcional.
- `GET /stock/vencimientos?dias=N` (stock.ver): lotes con saldo que vencen en N días o ya
  vencidos.
- Clave de idempotencia opcional en los POST (cabecera), para el lote del #10.
- Reglas con nombre en `reglas.py` (stock insuficiente, sobre el tope, falta vencimiento,
  vencimiento no aplica, producto inexistente, lote inexistente).

## Hecho cuando

- Ingresar a un lote y a un producto sin lote funciona.
- El saldo coincide con la suma de movimientos (prueba que lo recalcula y compara).
- FEFO elige el lote correcto, repartiendo si hace falta.
- Una prueba de concurrencia (salidas simultáneas que juntas superan el saldo) deja el saldo en
  cero como mínimo y rechaza las sobrantes.
- Pruebas contra Postgres real, auditoría, docs (02, 04, 08) y `make test-backend lint-backend`
  en verde.

## Queda para quien construya

Nombres exactos de columnas e índices, mensajes de las reglas, el orden FEFO en SQL y la forma
de la clave de idempotencia.
