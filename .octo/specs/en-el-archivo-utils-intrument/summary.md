## Overview

Se agregan a `utils_instrument` dos funciones que sirven para validar órdenes antes del envío: `is_within_price_bands`, que indica si un precio cae dentro de la banda BYMA del instrumento, y `get_best_possible_price`, que devuelve la mejor punta del libro desplazada un tick. Los porcentajes de banda salen de un TOML versionado, no del código, y la lógica pura vive en `app.domain`.

## Changes

- **Bandas de precio:** `backend/config/price_bands.toml` con los valores del Anexo BYMA N° 3569 (5 % renta variable, 3 % renta fija) y la asignación de los 8 `InstrumentType`. Un archivo inválido o incompleto impide arrancar el backend.
- **Mejor precio posible:** usa una sola llamada a `get_latest`. Toma la punta del lado pedido (`BI` o `OF`), cae al precio base si la punta está vacía y devuelve `None` si no hay precio.
- **Cambio de firma de `get_tick_size`:** pasa a ser sincrónica y sin I/O, `get_tick_size(symbol, instrument_type, side, price, *, tick_sizes=None)`. El tick se calcula con el precio de referencia real. No había consumidores fuera de los tests.
- **Dominio puro:** `app/domain/price_bands.py` (validación del TOML, límites de banda en `Decimal`) y `app/domain/best_price.py` (mejor nivel válido, desplazamiento por tick). `import-linter` también prohíbe `market_data_client` en `app.domain`.
- **Arranque y configuración:** `Settings.price_bands_file` con `PRICE_BANDS_FILE` opcional. El `lifespan` carga la configuración y registra `price_bands_loaded`.
- **Refactor sin cambio de comportamiento:** `get_base_price` se divide en `_fetch_snapshot` y `_base_price_from_snapshot`.
- **Decisiones de la spec:** los tipos `FUTURO`, `OPCION_SOBRE_ACCION` y `OPCION_SOBRE_FUTURO` devuelven `True` sin consultar market data, en lugar de lanzar error.

## Files

- `backend/config/price_bands.toml` — porcentajes del Anexo BYMA N° 3569 y asignación de cada `InstrumentType` a una banda o a `sin_banda`.
- `backend/app/domain/price_bands.py` — parseo y validación de la config, y cálculo de límites y pertenencia a la banda en `Decimal`.
- `backend/app/domain/best_price.py` — mejor precio válido del libro y desplazamiento de un tick, sin I/O.
- `backend/app/services/utils_instrument.py` — `is_within_price_bands`, `get_best_possible_price`, carga de la config de bandas, nueva firma de `get_tick_size` y división de `get_base_price`.
- `backend/app/core/config.py` — `DEFAULT_PRICE_BANDS_FILE` y `Settings.price_bands_file`.
- `backend/app/main.py` — carga de la config de bandas en el `lifespan` y log `price_bands_loaded`.
- `backend/pyproject.toml` — `market_data_client` agregado a `forbidden_modules` del contrato «Dominio puro».
- `.env.example` — `PRICE_BANDS_FILE` comentada, con valor de ejemplo.
- `backend/CLAUDE.md` — convención de que las bandas viven en `config/price_bands.toml`.
- `CHANGELOG.md` — entradas en `[Unreleased]`, incluido el cambio de firma de `get_tick_size`.
- `backend/tests/test_utils_instrument_service.py` — tests adaptados a la firma nueva de `get_tick_size` y casos nuevos de las dos funciones.
- `backend/tests/test_config.py` — default y override de `PRICE_BANDS_FILE`.
- `backend/tests/test_price_bands_domain.py` — parseo de la config y límites de banda, con Hypothesis.
- `backend/tests/test_best_price_domain.py` — mejor punta y desplazamiento por tick, con casos borde.
- `backend/tests/test_price_bands_config_file.py` — el TOML versionado contra el Anexo, carga desde disco y recarga.
- `.octo/specs/en-el-archivo-utils-intrument/requirements.md` — requisitos, criterios de aceptación y decisiones resueltas.
- `.octo/specs/en-el-archivo-utils-intrument/plan.md` — plan de implementación, tareas por ola y decisiones críticas.
- `.octo/specs/en-el-archivo-utils-intrument/tasks.md` — seguimiento de tareas de la spec.

**Desvíos respecto del spec:**
- `requirements.md` todavía dice en AC-8 que los tipos sin banda lanzan `DomainError`. La decisión resuelta y la implementación devuelven `True`. El plan ya marca esto como pendiente de reescribir.
- `price_bands.py` no reutiliza `to_config_decimal`. Tiene su propio helper de validación y rechaza `sin_banda` como nombre de banda. Está documentado como decisión crítica T1 del plan.

**No verificado:** no ejecuté `scripts/gate.sh backend full` en esta sesión. Este recap se basa en la lectura de la spec, los diffs y los archivos.