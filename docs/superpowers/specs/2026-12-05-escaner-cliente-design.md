# Escáner de precios del cliente (diseño del hito #11)

Estado: borrador para aprobar.

## Por qué

Un cliente abre la app sin registrarse, escanea un producto (o escribe el código) y ve enseguida
el precio vigente del local donde está, con imagen y promoción. Un cambio de precio se ve de
inmediato. El paquete de escáner destraba además las pantallas de la app Negocio (#8, #9) y el
cobro en mostrador (0.2).

## Objetivos

- Sucursal elegida por cercanía, siempre visible, con poco paso extra.
- Precio vigente y promoción por EAN, con límites contra el abuso.
- Cada escaneo queda guardado como evento, con la ubicación y la sucursal considerada.

## No objetivos

- QR del local (descartado: agrega fricción).
- Polígonos (quedan para después, como parte del alta de un local y sus sucursales).
- Pantallas de la app Negocio, incluida la de ubicación de la sucursal.
- Catálogo navegable, compra, cuenta del cliente, análisis sobre los eventos.

## Decisiones del usuario

- Cercanía a un punto (lat, long) para arrancar; más adelante, polígonos creados en el alta.
- El alta de sucursales y su ubicación (GPS, o lat y long a mano) es de la app Negocio. La app
  Cliente no da de alta nada.
- Radio por defecto 50 m, configurable.
- Con GPS impreciso se amplía la búsqueda hasta 150 m más, configurable.
- Una sucursal sin ubicación (incompleta) no aparece en las listas.
- Con GPS confiable, la lista de «Cambiar» solo trae sucursales cercanas.
- Con GPS apagado, negado o impreciso, el cliente elige a mano del listado completo de
  sucursales completas. Por defecto aparece la sucursal de su último escaneo; si nunca escaneó,
  tiene que elegir.
- Cada escaneo es un evento guardado, que incluye al menos la ubicación y la sucursal.

## Mis decisiones (a corregir)

- **Cuándo el GPS es «impreciso sin remedio».** Radio efectivo = radio + min(precisión,
  ampliación máxima). Si la precisión supera `ubicacion_precision_max_m` (150) o no hay ninguna
  sucursal en el radio efectivo, se pasa a elección manual. Claves de config:
  `ubicacion_radio_m` (50), `ubicacion_ampliacion_max_m` (150), `ubicacion_precision_max_m`.
- **Sucursal completa:** activa, con nombre y ubicación. Se suma `direccion` (opcional) para
  distinguir en la lista.
- **Promoción** por producto del negocio (vale en todas sus sucursales), con precio, desde y
  hasta, sin solaparse. Se aplica al leer, no se materializa en `precios_vigentes`, para que
  empiece y termine sola. Esto cambia lo escrito en el plan.
- **El evento** guarda: usuario (anónimo), negocio, sucursal, EAN, producto si existe, precio y
  promoción mostrados, lat, long y precisión (vacíos si no hay GPS), distancia, cómo se eligió
  la sucursal (`cercania`, `manual`, `ultima`) y la hora. Append-only.
- **Privacidad:** guardar la ubicación contradice lo escrito en el Doc 2 («no se guardan»). Se
  actualiza el doc, la app avisa antes de pedir el permiso, y se agrega la pregunta a
  `docs/validar-profesional/abogado.md` (consentimiento y retención, Ley 25.326). **Sin
  validar.**
- Producto que el local no tiene: se dice que no está, sin precio. Producto sin precio
  calculable: «consultá en el local». Ambos generan evento.
- Imagen: la URL del catálogo; si no hay o falla, una de reemplazo.

## Enfoques considerados

Cercanía:
1. **Punto y radio (elegido).** Ya probado en almacenero; alta simple. Confunde locales pegados,
   por eso la sucursal está siempre visible y se puede cambiar.
2. **Polígonos.** Más precisos, pero piden dibujarlos en el alta. Después.
3. **QR del local.** Exacto, pero agrega un paso. Descartado.

Registro del escaneo:
1. **El mismo pedido que lee el precio registra el evento (elegido).** Un solo viaje y no se
   pierde ninguno.
2. **Evento aparte enviado por la app.** Permite encolar sin conexión, pero sin conexión tampoco
   hay precio, y duplica pedidos.

## Backend

- `sucursales`: `ubicacion geography(point, 4326)` y `direccion`. La columna admite vacío por lo
  ya cargado; el alta y la edición por API exigen ubicación en las sucursales nuevas.
- `promociones` (negocio, producto, precio, desde, hasta) y endpoints de alta, baja y lista con
  `precios.editar`.
- `escaneos`, append-only, con RLS por negocio.
- API para cualquier sesión, incluida la anónima:
  - `GET /v1/sucursales/cercanas?lat=&lng=&precision=`: las cercanas, ordenadas, o
    `confiable: false` si hay que elegir a mano.
  - `GET /v1/sucursales`: todas las completas, con la del último escaneo marcada.
  - `POST /v1/sucursales/{id}/escaneos` (EAN y ubicación): registra y devuelve producto, imagen,
    precio y promoción. Nunca costo, margen ni stock.
- Límites por IP y por sesión en la lectura, configurables.

## App Cliente

- `packages/scanner`: cámara con `mobile_scanner` (`ean13`, `ean8`, `upcA`, `upcE`, sin
  duplicados) y entrada manual de EAN.
- Sesión anónima guardada en el dispositivo; ubicación con `geolocator`.
- Pantallas: escáner con la sucursal arriba, resultado, elección de sucursal, «Datos y
  licencias», ayuda. Textos por `.arb`; permisos de cámara y ubicación en Android e iOS.

```
 Estás viendo: Kiosco Centro (20 m)   [Cambiar]
 ---------------------------------------------
 [ cámara: apuntá al código ]
 [ escribir el código ]
```

Sin GPS confiable, arriba dice que no se pudo confirmar la ubicación y muestra la sucursal del
último escaneo; sin escaneos previos, abre la lista antes de escanear.

## Entrega

Dos PR sobre el mismo issue: primero backend, después app Cliente.

## Hecho cuando

- Con un celular real, en la red local, se escanea un producto cargado (por API, porque la app
  Negocio todavía no tiene pantallas) y se ve su precio en pocos segundos.
- Un cambio de precio o una promoción vigente se refleja en el escaneo siguiente.
- Cada escaneo queda guardado con sucursal y ubicación.
- Pruebas de backend contra Postgres real y de Flutter; compila para Android e iOS (simulador).
- Se anota qué entrega `mobile_scanner` para UPC-A.

## Queda para quien construya

Nombres de columnas y reglas, cupos concretos, forma exacta de las respuestas y el guardado de
la sesión.
