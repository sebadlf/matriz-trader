# Changelog

Todos los cambios relevantes de este proyecto se documentan en este archivo.

El formato sigue [Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/)
y el proyecto usa [Semantic Versioning](https://semver.org/lang/es/).

## [Unreleased]

## [0.7.0] - 2026-12-09

### Added

- `is_within_price_bands(instrument_source, market_data_source, symbol, price)` (`backend/app/services/utils_instrument.py`): `True` si `price` cae dentro de la banda del tipo de instrumento sobre el precio base, límites incluidos (`[base × (1 − pct/100), base × (1 + pct/100)]`, sin redondear al tick ni dividir por 100). Un precio cero, negativo, NaN o infinito devuelve `False` sin consultar ninguna fuente. Los tipos asignados a `"sin_banda"` (`FUTURO`, `OPCION_SOBRE_ACCION`, `OPCION_SOBRE_FUTURO`) devuelven `True` sin consultar market data. Los errores de clasificación y de market data se propagan.
- `get_best_possible_price(instrument_source, market_data_source, symbol, side)`: mejor punta del libro desplazada un tick (`BUY`: mejor bid + tick; `SELL`: mejor ask − tick), con una sola llamada a `get_latest`. Ignora niveles `None`, NaN, infinitos, cero o negativos. Si el lado está vacío, usa el precio base del mismo snapshot. Devuelve `None` si no hay precio de referencia, si la market data no tiene el símbolo o si en `SELL` el resultado queda ≤ 0. `TickSizeNotDefinedError` se lanza antes de consultar market data; `MarketDataUnavailableError` y `UnclassifiedInstrumentError` se propagan.
- `backend/config/price_bands.toml`: bandas del Anexo de la Circular BYMA N° 3569 (versión 08-09-2025): 5 % para renta variable (`ACCION`, `CEDEAR`) y 3 % para renta fija (`BONO`, `OBLIGACION_NEGOCIABLE`, `LETRA`). Tiene que asignar todos los `InstrumentType`.
- Dominio puro `backend/app/domain/price_bands.py` (`parse_price_bands_config`, `band_limits`, `is_price_within_band`) y `backend/app/domain/best_price.py` (`is_valid_price`, `best_level_price`, `shift_by_tick`), con aritmética `Decimal` exacta.
- Variable opcional `PRICE_BANDS_FILE` (`Settings.price_bands_file`) para apuntar a otro archivo de bandas. Por defecto usa `backend/config/price_bands.toml`.

### Changed

- **Cambio de firma:** `get_tick_size` pasa de `async get_tick_size(instrument_source, market_data_source, symbol, side)` a la función sincrónica y sin I/O `get_tick_size(symbol, instrument_type, side, price, *, tick_sizes=None)`. Ya no resuelve el tipo ni consulta el precio base: devuelve el tick del rango donde cae `price` en la tabla del tipo (`symbol` decide Panel líder o general en `ACCION`). Un tipo sin tabla sigue lanzando `TickSizeNotDefinedError`.
- El backend carga la tabla de bandas al arrancar y registra `price_bands_loaded` con la versión y la ruta. Si el archivo falta o es inválido (porcentaje no decimal, ≤ 0 o ≥ 100, tipo desconocido o sin asignar, banda inexistente), no arranca y el error nombra el archivo y la clave.
- El contrato «Dominio puro» de import-linter prohíbe también `market_data_client` en `app.domain`.

### Notas

- `get_best_possible_price` no verifica que el resultado quede dentro de las bandas ni que no cruce la punta contraria del libro, y no redondea al tick un precio de referencia que no sea múltiplo del tick.

## [0.6.0] - 2026-12-07

### Added

- `get_base_price(source, symbol, *, market_id=None)` (`backend/app/services/utils_instrument.py`): precio de referencia de un instrumento según `market-data-client` (`get_latest`), en este orden: último operado (`LA.price`), apertura (`OP`) o cierre del día anterior (`CL.price`). Un valor `None`, NaN, infinito, cero o negativo cuenta como ausente. Devuelve `Decimal` (convertido vía `str`) y no divide por 100.
- `get_tick_size(instrument_source, market_data_source, symbol, side)`: alteración mínima de precio para desplazar el precio base hacia arriba (`BUY`) o hacia abajo (`SELL`). Combina `get_instrument_type`, `get_base_price` y la tabla del tipo. Si el precio base cae justo en un límite, `SELL` usa el tick del rango que termina ahí y `BUY` el del rango siguiente (Panel líder a 100: `0.10` y `0.25`). `side` indica la dirección del precio, no la punta del libro.
- `backend/config/tick_sizes.toml`: tablas del Anexo de la Circular BYMA N° 3569 (versión 08-09-2025), con Renta Fija, Letras, Panel líder y CEDEARs, y Panel general. Incluye la asignación de cada `InstrumentType` a una tabla o a `"sin_tabla"` y la lista de acciones del Panel líder. Los valores son strings decimales y se leen con `tomllib` sin pasar por `float`. Las tablas de renta fija se aplican sobre el precio cada 100 nominales.
- Dominio puro `backend/app/domain/tick_size.py`: valida la configuración (`parse_tick_size_config`), elige la tabla (`resolve_table`; una `ACCION` del Panel líder usa esa tabla y el resto, Panel general) y busca el tick (`lookup_tick`).
- Variable opcional `TICK_SIZES_FILE` (`Settings.tick_sizes_file`) para apuntar a otro archivo de ticks. Por defecto usa `backend/config/tick_sizes.toml`.
- Errores de dominio `MarketDataSymbolNotFoundError` (`404`) si la market data no tiene el símbolo, `BasePriceUnavailableError` (`422`) si no hay ningún precio válido y `TickSizeNotDefinedError` (`422`) para `FUTURO`, `OPCION_SOBRE_ACCION` y `OPCION_SOBRE_FUTURO`, que no figuran en el Anexo. Si `market-data-client` o la red fallan, se lanza `MarketDataUnavailableError` (`502`) y se registra el log `base_price_fetch_failed`, sin incluir el mensaje del error.

### Changed

- El backend carga la tabla de ticks al arrancar y registra `tick_sizes_loaded` con la versión y la ruta. Si el archivo falta o es inválido, no arranca: el error nombra el archivo y la tabla o el rango. Se consideran inválidos un tick no positivo, límites no crecientes, un rango abierto en el medio, un tipo sin decidir o un símbolo duplicado. Para tomar un cambio del TOML hay que reiniciar el backend.
- `backend/Dockerfile` copia `config/` en las imágenes `dev` y `prod`, y `docker-compose.dev.yml` monta `./backend/config` como solo lectura para editar los ticks sin rebuild.

### Notas

- Antes de operar con acciones hay que confirmar contra la publicación vigente de BYMA la composición del Panel líder y el formato del símbolo de Matriz (`"MERV - XMEV - GGAL - 48hs"`).

## [0.5.0] - 2026-11-25

### Added

- `InstrumentType` (`backend/app/domain/utils_instrument.py`): enum con nombres estables para el tipo de instrumento (`ACCION`, `CEDEAR`, `BONO`, `OBLIGACION_NEGOCIABLE`, `LETRA`, `FUTURO`, `OPCION_SOBRE_ACCION`, `OPCION_SOBRE_FUTURO`), resuelto a partir del código CFI (ISO 10962) por igualdad exacta: `ESXXXX`, `EMXXXX`, `DBXXXX`, `DBXXFR`, `DYXTXR`, `FXXXSX`, `OCASPS`/`OPASPS` y `OCAFXS`/`OPAFXS`.
- `should_divide_price_by_100(instrument_type)`: regla pura que devuelve `True` para `BONO`, `OBLIGACION_NEGOCIABLE` y `LETRA`, y `False` para el resto. Usa un `match` exhaustivo con `assert_never`, así que un miembro nuevo del enum sin regla hace fallar mypy.
- `get_instrument_type(source, symbol, market_id="ROFX")` (`backend/app/services/utils_instrument.py`): consulta un solo instrumento con `get_instrument_detail` de `matriz-client`, lo clasifica y guarda el tipo en memoria 10 minutos, medidos con el `Clock` inyectable. Solo cachea resoluciones exitosas.
- Errores de dominio `InstrumentNotFoundError` (`404`), si Matriz devuelve un detalle cuyo símbolo o mercado no coincide exactamente, y `UnclassifiedInstrumentError` (`422`), si el `cficode` es `null` o no está en la tabla; este último registra además el log `instrument_type_unclassified` con `symbol`, `market_id` y `cficode`. Nunca se devuelve un tipo «desconocido».
- Las excepciones de `matriz-client` y de red se propagan sin traducir.

## [0.4.0] - 2026-11-24

### Added

- `GET /api/market-data` (`operation_id` `listMarketData`, tag `market-data`): devuelve el último snapshot de todos los instrumentos activos del catálogo de `market-data-client`, paginando la librería hasta agotar los resultados. Cada fila trae símbolo, mercado, mejor bid y ask (precio y cantidad), último operado (precio, cantidad y hora), apertura, máximo, mínimo, cierre, settlement, interés abierto, volumen, `staleness_seconds` y la fecha de recepción.
- Campo calculado `spread_pct = (ask − bid) / ((ask + bid) / 2) × 100`, con aritmética `Decimal` y 4 decimales (`ROUND_HALF_EVEN`). Es `null` si falta el bid o el ask, o si alguno de sus precios es ≤ 0; con el libro cruzado es negativo.
- Todos los numéricos viajan como `string` (`Decimal` en el backend, nunca `float`), las fechas en ISO 8601 UTC y los valores ausentes como `null`, nunca `"0"`. Un instrumento sin datos aparece igual, con `symbol`, `market_id` y el resto en `null`.
- Pantalla `/market-data` con una tabla de una fila por instrumento y la columna `Spread %` (2 decimales). Filtros por símbolo (contiene, sin distinguir mayúsculas) y por mercado (selección múltiple), combinados y guardados en la URL (`?symbol=al30&market=ROFX`), con estado «Ningún instrumento coincide con los filtros» y acción «Limpiar filtros».
- La pantalla se refresca cada 5 s (se pausa con la pestaña oculta), tiene un botón «Actualizar» y muestra la hora de la última actualización exitosa. Maneja carga, lista vacía («No hay instrumentos suscriptos»), error inicial con `correlationId` y botón «Reintentar», y error de actualización conservando los últimos datos.
- Si `market-data-client` falla (autenticación, timeout, red, 5xx o paginación sin fin), el backend responde `502` con `application/problem+json` y `correlation_id`, sin datos parciales, y registra `market_data_fetch_failed` con el tipo de error y sin secretos.

### Changed

- El presupuesto de size-limit sube de 240 kB a 370 kB gzip por la `Table` y el `Select` de AntD en el chunk lazy de `/market-data`; la carga inicial no cambia.
- El color de placeholder del tema (`colorTextPlaceholder`) es más oscuro en toda la app para cumplir el contraste de WCAG 2.2 AA.

## [0.3.0] - 2026-11-24

### Added

- Variables de configuración de las librerías internas en el `.env` de la raíz: `PRIMARY_USER`, `PRIMARY_PASSWORD` y `PRIMARY_BASE_URL` (`matriz-client`), y `MARKET_DATA_CLIENT_ID`, `MARKET_DATA_CLIENT_SECRET`, `MARKET_DATA_AUDIENCE`, `MARKET_DATA_AUTH0_TOKEN_URL` y `MARKET_DATA_BASE_URL` (`market-data-client`). `.env.example` las documenta en dos secciones, con un comentario por variable y placeholders no secretos.
- `Settings` (`backend/app/core/config.py`) expone las ocho variables como campos tipados con los mismos nombres que leen las librerías: credenciales no vacías, secretos como `SecretStr` y URLs como `HttpUrl` (solo `http`/`https` absolutas). `PRIMARY_BASE_URL` y `MARKET_DATA_BASE_URL` tienen como default el de cada librería (reMarkets y market data develop).
- Al arrancar, el backend registra el log `external_endpoints` con los hosts efectivos de Primary, market data y Auth0, sin credenciales ni URLs completas, para que quede a la vista contra qué entorno opera.

### Changed

- Las seis credenciales son obligatorias: si falta alguna o está vacía (o solo tiene espacios), `python -m app` y `alembic` salen con código 1 y nombran cada variable en stderr. Un `.env` anterior a esta versión tiene que completarse a partir de `.env.example`.
- `load_settings()` imprime una línea `VARIABLE: mensaje` por error, sin el valor recibido, y corta el traceback encadenado, de modo que `PRIMARY_PASSWORD` y `MARKET_DATA_CLIENT_SECRET` nunca aparecen en stderr.
- Los tests del backend (`test_env` en `backend/tests/conftest.py`) y el job `migrations` de CI definen credenciales ficticias.

## [0.2.0] - 2026-11-23

### Added

- `scripts/gate.sh` como único punto de entrada de los gates (`backend`, `frontend`, `e2e`, `migrations`, `changed`, `branch` y `file`, en modo `quick` o `full`). Lo invocan CI, lefthook, los hooks de Claude Code, el hook de Octo y la ejecución manual. `scripts/verify-guards.sh` inyecta violaciones de prueba (`scripts/guard-probes/`) y falla si alguna herramienta deja de detectarlas.
- CI en GitHub Actions (`.github/workflows/ci.yml`) con los jobs `backend`, `frontend`, `e2e`, `migrations`, `security` y `workflow-lint`, más el agregador `ci-ok`. Usa filtros por rutas, caché de dependencias, `permissions: {}` y acciones fijadas por SHA. `market-libs` se instala con el secret `MARKET_LIBS_TOKEN`. El ruleset de `main` está en `.github/rulesets/main.json` y la plantilla de PR, en `.github/pull_request_template.md`.
- Hooks de git con lefthook (`lefthook.yml`): gate `quick` por módulo tocado, guard de `generated/` sin `openapi.json`, gitleaks sobre lo stageado y formato Conventional Commits del mensaje.
- Hooks de Claude Code (`.claude/settings.json`, `.claude/hooks/`): bloqueo de archivos generados y protegidos (`PreToolUse`), formato y lint del archivo editado (`PostToolUse`) y gate `full` de los módulos con cambios antes de terminar el turno (`Stop`).
- Backend: capas verificadas con import-linter (`app.scripts` → `app.main` → `app.api` → `app.services` → `app.db | app.schemas` → `app.domain` → `app.core`); errores RFC 9457 (`application/problem+json`, `ProblemDetails`) con `correlation_id`; logging estructurado con structlog y asgi-correlation-id (header `X-Request-ID`, redacción de secretos); `Clock` inyectable en UTC; tipos `Price`, `Quantity` y `Money` sobre `Decimal`, y Alembic con la plantilla async.
- Tests del backend: cobertura de branches ≥ 85 % (pytest-cov), orden aleatorio (pytest-randomly), propiedades con Hypothesis, contrato con Schemathesis sobre `openapi.json`, PostgreSQL 17 con testcontainers (`pytest -m db`) y tests de arquitectura que rechazan `float` en campos de precio, cantidad o monto.
- Frontend: reglas de dependencia entre carpetas con dependency-cruiser (`vp run lint:arch`), código sin usar con knip (`vp run lint:unused`), cobertura ≥ 70 % con `@vitest/coverage-v8`, MSW 2 con handlers generados por Orval, accesibilidad WCAG 2.2 AA con `@axe-core/playwright` y presupuesto de bundle (240 kB gzip) con size-limit.
- Frontend: `ApiError` (`status`, `title`, `detail`, `correlationId`) lanzado por el mutator ante `application/problem+json`, y formatters de precio y cantidad `es-AR` en `src/utils/format.ts`.
- Seguridad: gitleaks, `scripts/audit.py` (pip-audit y OSV-Scanner contra `security-allowlist.toml`, con motivo y vencimiento por entrada), actionlint, zizmor y Renovate (`renovate.json`, `minimumReleaseAge` de 7 días y seguimiento de los tags de `market-libs`).
- `backend/CLAUDE.md` y `frontend/CLAUDE.md` con las convenciones de cada módulo y las reglas obligatorias para la primera feature que envíe órdenes: `client_order_id` único, controles de riesgo, kill switch, auditoría de solo inserción, rate limiting y confirmación en la UI.

### Changed

- Ruff suma los grupos `ASYNC`, `FAST`, `S`, `DTZ`, `BLE`, `TRY`, `T20`, `ERA`, `PT`, `PIE`, `RET`, `C4`, `PTH`, `LOG`, `G`, `PERF`, `TC`, `ARG`, `FURB`, `TID`, `PL`, `C90` y `FBT`, y cada excepción tiene su justificación. `tests/test_tooling.py` falla si se quita alguno.
- Oxlint activa las categorías `correctness` y `suspicious` y prohíbe `any`, `!`, `console`, `enum`, `dangerouslySetInnerHTML`, `fetch` fuera del mutator e imports relativos que suben más de un nivel. TypeScript suma `exactOptionalPropertyTypes`, `noPropertyAccessFromIndexSignature`, `verbatimModuleSyntax` y otros flags estrictos.
- `CLAUDE.md` en la raíz queda reducido a contexto, comandos, Definición de terminado y checklist, y remite a los `CLAUDE.md` de cada módulo. Se completó el steering de Octo (`.octo/steering/`).
- Los colores primario, de link y de texto secundario del tema (`src/app/theme.ts`) se oscurecieron para cumplir el contraste WCAG AA.

### Fixed

- El hook de Octo `.octo/hooks/code-validate-improve.json` ya no corre `npm run typecheck`, un comando que no existía; ahora corre `scripts/gate.sh branch full`.

### Notas

- Los escenarios que dependen de GitHub (filtro por rutas, caché, secret ausente, ruleset aplicado y `ci-ok` en menos de 10 min) se verifican en el primer PR. Antes hay que crear el secret `MARKET_LIBS_TOKEN` y aplicar `.github/rulesets/main.json`.

## [0.1.0] - 2026-11-23

### Added

- Esqueleto del monorepo con los módulos `backend/` y `frontend/` y un único `.env` en la raíz (ignorado por git), documentado en `.env.example`.
- Backend en Python 3.13 con FastAPI, SQLAlchemy 2.0 async (PostgreSQL 17 + psycopg 3), pydantic-settings y uv, con `market-data-client` (`market-data-client-v0.7.1`) y `matriz-client` (`matriz-client-v0.4.0`) instaladas por SSH desde `gravity-quant/market-libs`.
- Endpoint `GET /api/health` y esquema OpenAPI versionado en `backend/openapi.json`, exportable con `uv run python -m app.scripts.export_openapi`.
- Validación de la configuración al arrancar: `python -m app` sale con código 1 y `Configuración inválida: <VARIABLE>` si falta una variable o es inválida.
- Calidad del backend: Ruff (con las reglas `ANN` sin excepciones), mypy `strict` con el plugin `pydantic.mypy` y pytest + pytest-asyncio + `httpx.AsyncClient`, incluido un test que detecta un `openapi.json` desactualizado.
- Frontend en React 19 + TypeScript `strict` sobre Vite+ (`vp`), con Ant Design 6, React Router 7, Zustand y TanStack Query, organizado en `app/`, `api/`, `screens/`, `components/`, `layouts/`, `hooks/`, `stores/`, `utils/`, `constants/`, `types/` y `test/`.
- Cliente de la API generado con Orval 8 (`vp run generate:api`, variante react-query) a partir de `backend/openapi.json`, con un único mutator `fetch` en `src/api/mutator.ts`.
- Pantalla de inicio que consulta `GET /api/health` y pantalla 404 para rutas desconocidas.
- Tests unitarios con `vp test` (Vitest + React Testing Library y el helper `renderWithProviders()`) y tests e2e con Playwright (`vp run e2e`), que mockean `/api/health` y no necesitan backend.
- Docker Compose en dos archivos independientes: `docker-compose.dev.yml` (recarga automática en backend y frontend) y `docker-compose.prod.yml` (imágenes sin herramientas de desarrollo y nginx que sirve el build y hace proxy de `/api`). Cada servicio se puede levantar por separado y PostgreSQL persiste en un volumen con nombre.
- `CLAUDE.md` con las convenciones, reglas de dependencia y comandos del proyecto, y `README.md` con la instalación y el uso.

### Notas

- Los `docker compose ... up --build` de ambos modos todavía no se verificaron de punta a punta (el daemon de Docker no pudo descargar imágenes en la máquina de verificación); `docker compose config` y el servicio `db` sí funcionan.
- `vp lint` y `vp check` muestran un warning conocido (`react/only-export-components` en `src/app/router.tsx`).
