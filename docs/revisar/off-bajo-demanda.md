# Carga bajo demanda desde Open Food Facts

**Estado:** abierto, a revisar con una versión estable. **Hito:** #8, segunda parte.

## Qué se averiguó (2026-11-28)
- La API de lectura de OFF es **gratuita y no pide clave**.
- Pide un `User-Agent` propio con contacto (`NombreApp/versión (email)`). Acá se usa un nombre genérico configurable, sin datos personales, hasta decidir qué contacto publicar.
- **Tope documentado: 15 consultas por minuto por IP** para leer un producto (10 para búsquedas). Pasarse puede terminar en un bloqueo de la IP. Todos los negocios salen por la IP del backend, así que el límite es compartido.
- Datos bajo ODbL: atribución y compartir igual. La pantalla «Acerca de» ya los nombra (Doc 7 §Atribuciones).

## Qué hay que revisar
- Si el tope de 15 por minuto alcanza con varios negocios dando altas a la vez (hoy: uno).
- Si conviene registrar el contacto real en el `User-Agent` o pedir a OFF un acuerdo de uso.
- Si la API cambia de condiciones o pasa a pedir autenticación: el alta a mano sigue funcionando, esta carga es un atajo.
- La alternativa sin API es cargar más países en bloque (Doc 7 §Alcance de OFF), que no entra en el plan gratuito de Supabase.

## Diseño de respaldo
Si OFF no está disponible o no tiene el producto, el alta pide solo EAN y nombre (como almacenero): lo demás queda vacío y se completa después.
