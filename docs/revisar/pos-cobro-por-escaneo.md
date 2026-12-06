# Cobro en mostrador escaneando productos

**Estado:** abierto. **Volver:** antes de planificar la etapa 0.2.

## Qué hay en el plan
- Doc 1 §POS y §Etapas (fila 0.2): venta por escaneo con cantidades, listado con subtotales y
  total, pagos mixtos, sesión de caja y arqueo. No entra en la 0.1.0.
- Doc 2: `ventas`, `venta_items` (precio, alícuota y total congelados), `pagos` (varios por
  venta), `sesiones_caja` y `movimientos_caja`.
- Base ya hecha: precio vigente por producto y stock por movimientos con FEFO. Faltan el
  paquete de escáner (#11), las tablas de venta, el tipo de movimiento `venta` en la API y la
  pantalla.

## A resolver
- **Venta sin stock cargado.** El stock no puede quedar en negativo (D64). Si el cajero escanea
  algo que figura en cero, ¿se rechaza la venta, se permite una excepción auditada o se ajusta
  el stock en el momento?
- **Listado.** Escanear dos veces suma cantidad; cómo se corrige o quita una línea; descuentos
  por línea o por total; varias ventas abiertas a la vez.
- **Productos sin código** o al peso: línea manual con monto
  (ver `productos-sin-ean-y-al-peso.md`).
- **Cambio de precio con una venta abierta.** Qué precio vale.
- **Lector.** Cámara del celular, o lector USB o Bluetooth en escritorio.
- **Comprobante** interno y opcional, con o sin IVA discriminado (ver issue #19).
- **Cobro y caja.** Medios de pago, vuelto, apertura y cierre de caja.
