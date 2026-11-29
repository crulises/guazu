-- Stock: libro de movimientos, lotes con vencimiento y saldo materializado (issue #9).
-- SQL plano y portable. Cantidades enteras (unidades); el dinero no interviene.
--
-- El saldo de cada producto, sucursal y lote es exactamente la suma de sus movimientos: lo
-- mantiene un trigger en la misma transaccion, y un check impide que baje de cero. El bloqueo de
-- fila de Postgres serializa a los concurrentes: el que dejaria el saldo negativo falla.

-- Un producto que controla vencimiento exige fecha al ingresar; uno que no, la rechaza.
alter table productos add column controla_vencimiento boolean not null default false;

-- --------------------------------------------------------------------------------------------
-- Lotes: agrupacion interna (producto, sucursal, vencimiento) para aplicar FEFO. `codigo` es el
-- numero de lote impreso en el envase: informativo, no forma parte de la clave.
-- --------------------------------------------------------------------------------------------
create table lotes (
  id uuid primary key default gen_random_uuid(),
  negocio_id uuid not null references negocios (id),
  sucursal_id uuid not null,
  producto_id uuid not null,
  vence_el date not null,
  codigo text,
  created_at timestamptz not null default now(),
  unique (id, negocio_id),
  foreign key (sucursal_id, negocio_id) references sucursales (id, negocio_id),
  foreign key (producto_id, negocio_id) references productos (id, negocio_id)
);
create unique index lotes_vencimiento_idx
  on lotes (negocio_id, sucursal_id, producto_id, vence_el);

-- --------------------------------------------------------------------------------------------
-- Movimientos: libro de solo-agregar. La cantidad lleva signo.
-- `venta`, `reserva` y `liberacion` estan permitidos pero sin endpoint (v0.2).
-- --------------------------------------------------------------------------------------------
create table movimientos_stock (
  id uuid primary key default gen_random_uuid(),
  negocio_id uuid not null references negocios (id),
  sucursal_id uuid not null,
  producto_id uuid not null,
  lote_id uuid,
  tipo text not null constraint movimientos_stock_tipo_check
    check (tipo in ('compra', 'devolucion', 'ajuste', 'merma', 'consumo_personal',
                    'retiro_sin_pago', 'venta', 'reserva', 'liberacion')),
  cantidad bigint not null constraint movimientos_stock_cantidad_check check (cantidad <> 0),
  referencia text,
  operacion_id uuid,
  usuario_id uuid not null references usuarios (id),
  rol text not null,
  -- clock_timestamp: dos movimientos de una misma transaccion quedan ordenados
  created_at timestamptz not null default clock_timestamp(),
  foreign key (sucursal_id, negocio_id) references sucursales (id, negocio_id),
  foreign key (producto_id, negocio_id) references productos (id, negocio_id),
  foreign key (lote_id, negocio_id) references lotes (id, negocio_id),
  constraint movimientos_stock_signo_check check (
    case tipo
      when 'compra' then cantidad > 0
      when 'devolucion' then cantidad > 0
      when 'merma' then cantidad < 0
      when 'consumo_personal' then cantidad < 0
      when 'retiro_sin_pago' then cantidad < 0
      else true
    end)
);
create index movimientos_stock_producto_idx
  on movimientos_stock (negocio_id, sucursal_id, producto_id, created_at desc);

create trigger movimientos_stock_historial
  before update or delete on movimientos_stock
  for each row execute function exigir_escritura_habilitada('historial');

-- --------------------------------------------------------------------------------------------
-- Saldos: una fila por (producto, sucursal, lote); el lote nulo (sin lote) cuenta como un valor.
-- --------------------------------------------------------------------------------------------
create table stock_saldos (
  negocio_id uuid not null references negocios (id),
  sucursal_id uuid not null,
  producto_id uuid not null,
  lote_id uuid,
  cantidad bigint not null constraint stock_saldos_cantidad_check check (cantidad >= 0),
  foreign key (sucursal_id, negocio_id) references sucursales (id, negocio_id),
  foreign key (producto_id, negocio_id) references productos (id, negocio_id),
  foreign key (lote_id, negocio_id) references lotes (id, negocio_id)
);
create unique index stock_saldos_clave_idx
  on stock_saldos (negocio_id, sucursal_id, producto_id,
                   coalesce(lote_id, '00000000-0000-0000-0000-000000000000'::uuid));

-- Primero se intenta sumar a la fila existente: el check se evalua sobre la fila propuesta de un
-- insert aunque despues resuelva en update, y una resta (-2) no puede pasar por ahi. Si no hay
-- fila, el saldo de partida es cero: el insert falla si el movimiento es negativo.
create function aplicar_movimiento_stock() returns trigger
language plpgsql security definer set search_path = public, pg_temp as $$
begin
  update stock_saldos set cantidad = cantidad + new.cantidad
  where negocio_id = new.negocio_id and sucursal_id = new.sucursal_id
    and producto_id = new.producto_id and lote_id is not distinct from new.lote_id;
  if not found then
    insert into stock_saldos (negocio_id, sucursal_id, producto_id, lote_id, cantidad)
    values (new.negocio_id, new.sucursal_id, new.producto_id, new.lote_id, new.cantidad)
    on conflict (negocio_id, sucursal_id, producto_id,
                 coalesce(lote_id, '00000000-0000-0000-0000-000000000000'::uuid))
    do update set cantidad = stock_saldos.cantidad + excluded.cantidad;
  end if;
  return new;
end $$;
create trigger movimientos_stock_saldo
  after insert on movimientos_stock
  for each row execute function aplicar_movimiento_stock();

-- --------------------------------------------------------------------------------------------
-- Operaciones: idempotencia de los POST (un reenvio devuelve la respuesta guardada).
-- --------------------------------------------------------------------------------------------
create table stock_operaciones (
  id uuid primary key default gen_random_uuid(),
  negocio_id uuid not null references negocios (id),
  clave text not null constraint stock_operaciones_clave_check check (length(btrim(clave)) > 0),
  respuesta jsonb not null,
  created_at timestamptz not null default now(),
  unique (negocio_id, clave)
);

-- --------------------------------------------------------------------------------------------
-- Auditoria: entidad nueva (la lista sigue cerrada)
-- --------------------------------------------------------------------------------------------
alter table auditoria drop constraint auditoria_entidad_check;
alter table auditoria add constraint auditoria_entidad_check
  check (entidad in ('usuario', 'negocio', 'sucursal', 'rol', 'membresia', 'plataforma_rol',
                     'config', 'catalogo_conflicto', 'catalogo_producto', 'sugerencia',
                     'producto', 'categoria', 'costo', 'condicion_fiscal', 'stock'));

-- --------------------------------------------------------------------------------------------
-- RLS y permisos
-- --------------------------------------------------------------------------------------------
alter table lotes enable row level security;
alter table movimientos_stock enable row level security;
alter table stock_saldos enable row level security;
alter table stock_operaciones enable row level security;

create policy lotes_aislado on lotes to guazu_app
  using (negocio_id = app_negocio_id()) with check (negocio_id = app_negocio_id());
create policy movimientos_stock_aislado on movimientos_stock to guazu_app
  using (negocio_id = app_negocio_id()) with check (negocio_id = app_negocio_id());
create policy stock_saldos_aislado on stock_saldos to guazu_app
  using (negocio_id = app_negocio_id()) with check (negocio_id = app_negocio_id());
create policy stock_operaciones_aislado on stock_operaciones to guazu_app
  using (negocio_id = app_negocio_id()) with check (negocio_id = app_negocio_id());

grant select, insert, update on lotes to guazu_app;
grant select, insert on movimientos_stock, stock_operaciones to guazu_app;
-- Los saldos los escribe solo el trigger (security definer).
grant select on stock_saldos to guazu_app;
