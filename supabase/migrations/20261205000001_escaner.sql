-- Escaner del cliente: ubicacion de sucursales, ofertas por sucursal y registro de escaneos
-- (issue #11). SQL plano y portable. Dinero en centavos (bigint).
--
-- La ubicacion del cliente NO se guarda en ninguna tabla: de un escaneo queda solo la sucursal
-- considerada, como se eligio y la precision del GPS en metros.

-- Para excluir rangos solapados junto con igualdad de uuid.
create extension if not exists btree_gist;

-- Una sucursal sin ubicacion esta incompleta y no se ofrece al cliente. Admite null por lo ya
-- cargado.
alter table sucursales add column ubicacion geography(point, 4326);
alter table sucursales add column direccion text;
create index sucursales_ubicacion_idx on sucursales using gist (ubicacion);

-- --------------------------------------------------------------------------------------------
-- Ofertas: una fila por (sucursal, producto, periodo). Las creadas juntas comparten `grupo_id`.
-- Se aplican al leer, no se copian a `precios_vigentes`: empiezan y terminan solas. El periodo
-- incluye `desde` y excluye `hasta`; sin `hasta`, no vence.
-- --------------------------------------------------------------------------------------------
create table promociones (
  id uuid primary key default gen_random_uuid(),
  negocio_id uuid not null references negocios (id),
  sucursal_id uuid not null,
  producto_id uuid not null,
  grupo_id uuid not null,
  precio_centavos bigint not null constraint promociones_precio_check
    check (precio_centavos > 0),
  desde timestamptz not null,
  hasta timestamptz constraint promociones_fechas_check check (hasta > desde),
  creado_por uuid,
  created_at timestamptz not null default now(),
  foreign key (sucursal_id, negocio_id) references sucursales (id, negocio_id),
  foreign key (producto_id, negocio_id) references productos (id, negocio_id),
  constraint promociones_sin_solape exclude using gist
    (sucursal_id with =, producto_id with =, tstzrange(desde, hasta) with &&)
);
create index promociones_producto_idx on promociones (negocio_id, producto_id);

-- --------------------------------------------------------------------------------------------
-- Escaneos: evento de solo-agregar. `promocion_id` va sin clave foranea para que dar de baja una
-- oferta no toque el historial.
-- --------------------------------------------------------------------------------------------
create table escaneos (
  id uuid primary key default gen_random_uuid(),
  negocio_id uuid not null references negocios (id),
  sucursal_id uuid not null,
  usuario_id uuid not null references usuarios (id),
  ean text not null,
  producto_id uuid,
  precio_centavos bigint,
  promocion_id uuid,
  precision_m integer constraint escaneos_precision_check check (precision_m >= 0),
  modo text not null constraint escaneos_modo_check
    check (modo in ('cercania', 'manual', 'ultima', 'unica')),
  created_at timestamptz not null default clock_timestamp(),
  foreign key (sucursal_id, negocio_id) references sucursales (id, negocio_id),
  foreign key (producto_id, negocio_id) references productos (id, negocio_id)
);
-- La ultima sucursal escaneada por cada usuario.
create index escaneos_usuario_idx on escaneos (usuario_id, created_at desc);

create trigger escaneos_historial
  before update or delete on escaneos
  for each row execute function exigir_escritura_habilitada('historial');

-- --------------------------------------------------------------------------------------------
-- Auditoria: entidad nueva (la lista sigue cerrada)
-- --------------------------------------------------------------------------------------------
alter table auditoria drop constraint auditoria_entidad_check;
alter table auditoria add constraint auditoria_entidad_check
  check (entidad in ('usuario', 'negocio', 'sucursal', 'rol', 'membresia', 'plataforma_rol',
                     'config', 'catalogo_conflicto', 'catalogo_producto', 'sugerencia',
                     'producto', 'categoria', 'costo', 'condicion_fiscal', 'stock',
                     'promocion'));

-- --------------------------------------------------------------------------------------------
-- RLS y permisos
-- --------------------------------------------------------------------------------------------
alter table promociones enable row level security;
alter table escaneos enable row level security;

create policy promociones_aislado on promociones to guazu_app
  using (negocio_id = app_negocio_id()) with check (negocio_id = app_negocio_id());
create policy escaneos_aislado on escaneos to guazu_app
  using (negocio_id = app_negocio_id()) with check (negocio_id = app_negocio_id());

grant select, insert, update, delete on promociones to guazu_app;
grant select, insert on escaneos to guazu_app;
