**Overview**

Se agregan `get_base_price` y `get_tick_size` a `utils_instrument` del backend, para obtener el precio de referencia de un instrumento y su tick size según el tipo, el precio y el lado de la orden. Los ticks salen del Anexo de la Circular BYMA N° 3569 (versión 08-09-2025) y viven en un TOML versionado, no en el código, para poder actualizarlos cuando el regulador cambie la tabla.

**Changes**

- **Configuración de ticks:** `backend/config/tick_sizes.toml` con las cuatro tablas del Anexo, la asignación de cada `InstrumentType` a una tabla o a `sin_tabla`, y la lista de símbolos del Panel líder. `Settings.tick_sizes_file` apunta a este archivo y se puede sobrescribir con `TICK_SIZES_FILE`.
- **Dominio puro:** `app/domain/tick_size.py` valida la configuración (rangos crecientes, rango abierto solo al final, decimales sin `float`, todos los tipos asignados), elige la tabla por tipo y símbolo, y busca el tick con la semántica de `side` (`BUY` sube, `SELL` baja; solo cambia el resultado en un límite exacto).
- **Servicio:** `get_base_price` toma `LA`, luego `OP`, luego `CL` de `market-data-client`. `get_tick_size` compone `get_instrument_type`, el precio base y la búsqueda, y propaga los errores sin tragárselos. La config se carga una vez por proceso (`get_tick_size_config`).
- **Errores:** tres subclases nuevas de `DomainError` (símbolo sin market data 404, precio base no disponible 422, tick no definido 422).
- **Arranque y despliegue:** el `lifespan` carga la config y no arranca si el TOML es inválido; Docker copia `config/` en los tres targets y Compose lo monta en modo lectura para editarlo sin rebuild.
- **Tests:** cobertura de dominio (límites ±1 tick, rangos abiertos, validación), del archivo real contra el Anexo, del servicio con dobles, de config y del arranque.
- **Pendiente antes de mergear:** la lista de Panel líder es la composición conocida y no está confirmada contra la publicación vigente de BYMA. El formato de símbolo de Matriz (`extract_ticker`) y el `market_id` de market data también siguen como preguntas abiertas en el plan. No corrí los gates en esta recap.

**Files**

- `.octo/specs/en-utils-instrument/requirements.md` — nuevo; requisitos, criterios AC-1 a AC-20 y decisiones resueltas (semántica de `side`, Panel líder, escala de renta fija, formato TOML).
- `.octo/specs/en-utils-instrument/plan.md` — nuevo; plan de implementación, tabla de archivos afectados, verificación por AC y tareas por ola.
- `.octo/specs/en-utils-instrument/tasks.md` — tareas T1 a T8 marcadas como completadas.
- `backend/config/tick_sizes.toml` — nuevo; tablas del Anexo BYMA, asignación por tipo y lista de Panel líder, con comentarios de fuente y de escala.
- `backend/app/domain/tick_size.py` — nuevo; tipos inmutables, validación de la config, elección de tabla y búsqueda del tick, todo sin I/O.
- `backend/app/services/utils_instrument.py` — `get_base_price`, carga y caché de la config, y `get_tick_size`, junto a la lógica existente de tipo de instrumento.
- `backend/app/domain/errors.py` — tres errores de dominio nuevos (símbolo sin market data, precio base no disponible, tick no definido).
- `backend/app/core/config.py` — `DEFAULT_TICK_SIZES_FILE` y el campo `tick_sizes_file` en `Settings`.
- `backend/app/main.py` — el `lifespan` carga la config al arrancar y loguea `tick_sizes_loaded`; un TOML inválido corta el arranque.
- `.env.example` — `TICK_SIZES_FILE` comentada, con su descripción.
- `backend/Dockerfile` — `COPY config ./config` en `dev`, `builder` y `prod`, para que el TOML entre en la imagen.
- `docker-compose.dev.yml` — monta `./backend/config` en `/app/config` como solo lectura.
- `backend/CLAUDE.md` — una línea sobre dónde viven los ticks y cómo se actualizan.
- `backend/tests/test_tick_size_domain.py` — nuevo; tests de validación, elección de tabla y búsqueda con límites ±1 tick.
- `backend/tests/test_tick_size_config_file.py` — nuevo; carga del TOML real y verificación de cada rango y de la asignación de tipos.
- `backend/tests/test_utils_instrument_service.py` — tests de `get_base_price` y `get_tick_size` con dobles de prueba.
- `backend/tests/test_config.py` — default y override de `TICK_SIZES_FILE`.
- `backend/tests/test_deps.py` — tests del `lifespan`: log `tick_sizes_loaded` y falla con un TOML inválido.
- `backend/tests/test_errors.py` — cambios en los tests de errores para cubrir las clases nuevas.