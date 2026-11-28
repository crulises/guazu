-- Memoria de las consultas a Open Food Facts (issue #8). SQL plano, portable a cualquier Postgres.
-- Que un EAN que OFF no tiene no se vuelva a pedir dentro de `off_reintento_dias`. La usa solo el
-- backend con su rol de servicio: sin RLS ni grants.
create table off_consultas (
    ean            text primary key constraint off_consultas_ean_check
                       check (ean ~ '^[0-9]{8,14}$'),
    encontrado     boolean not null,
    consultado_en  timestamptz not null default now()
);
