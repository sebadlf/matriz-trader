# Tasks — En el archivo utils_intrument

### Wave 1
- [x] T1: Crear `backend/app/domain/price_bands.py` (`PriceBandsConfig`, `PriceBandsConfigError`, `parse_price_bands_config`, `band_limits`, `is_price_within_band`) con `backend/tests/test_price_bands_domain.py` — _outcome: los límites y el parseo pasan los tests del dominio, con valores en el límite, apenas adentro y apenas afuera (AC-2, AC-3, AC-5, AC-10)_
- [x] T2: Crear `backend/app/domain/best_price.py` (`is_valid_price`, `best_level_price`, `shift_by_tick`) con `backend/tests/test_best_price_domain.py` — _outcome: la mejor punta y el desplazamiento por tick devuelven `Decimal` exactos o `None` en los casos borde (AC-12, AC-13, AC-14, AC-19, AC-20)_
- [x] T3: Agregar `backend/config/price_bands.toml`, `DEFAULT_PRICE_BANDS_FILE` y `Settings.price_bands_file` en `backend/app/core/config.py`, el bloque `PRICE_BANDS_FILE` en `.env.example` y sus tests en `backend/tests/test_config.py` — _outcome: `Settings().price_bands_file` apunta al TOML versionado por defecto y se puede cambiar por entorno (AC-4, AC-9)_
- [x] T4: Agregar `"market_data_client"` a `forbidden_modules` del contrato «Dominio puro» en `backend/pyproject.toml` — _outcome: `uv run lint-imports` rechaza que `app.domain` importe `market_data_client` (NFR)_

### Wave 2 (depends on T1, T3)
- [x] T5: Agregar `PriceBandsConfigLoadError`, `load_price_bands_config` y `get_price_bands_config` en `backend/app/services/utils_instrument.py`, cargarla en el `lifespan` de `backend/app/main.py` y crear `backend/tests/test_price_bands_config_file.py` — _outcome: el TOML versionado carga con los porcentajes del Anexo, y uno inválido o faltante corta el arranque nombrando archivo y clave (AC-4, AC-9, AC-10, AC-11)_

### Wave 3 (depends on T5)
- [x] T6: Dividir `get_base_price` en `_fetch_snapshot` y `_base_price_from_snapshot`, y cambiar `get_tick_size` a `def get_tick_size(symbol, instrument_type, side, price, *, tick_sizes=None)` con `_require_tick_table`. Adaptar `backend/tests/test_utils_instrument_service.py` — _outcome: los tests existentes de `get_base_price` pasan sin cambios y los de `get_tick_size` pasan con la firma nueva (Resolved Decision, AC-18)_

### Wave 4 (depends on T5, T6)
- [x] T7: Implementar `is_within_price_bands` en `backend/app/services/utils_instrument.py` con sus tests en `backend/tests/test_utils_instrument_service.py` — _outcome: devuelve `True` o `False` según la banda del tipo, `False` con precios no válidos sin consultar fuentes, `True` para tipos `sin_banda`, y propaga los errores (AC-1, AC-2, AC-3, AC-4, AC-5, AC-6, AC-7, AC-8)_

### Wave 5 (depends on T2, T6, T7)
- [x] T8: Implementar `get_best_possible_price` en `backend/app/services/utils_instrument.py` con sus tests en `backend/tests/test_utils_instrument_service.py` — _outcome: devuelve la punta ± tick, el fallback al precio base, `None` cuando no hay precio o el `SELL` queda <= 0, y propaga los errores de red, tick y clasificación (AC-12, AC-13, AC-14, AC-15, AC-16, AC-17, AC-18, AC-19, AC-20)_

### Wave 6 (depends on T8)
- [x] T9: Documentar `config/price_bands.toml` en `backend/CLAUDE.md`, agregar la entrada de `[Unreleased]` en `CHANGELOG.md` (incluido el cambio de firma de `get_tick_size`) y correr `scripts/gate.sh changed full` — _outcome: el gate full del backend sale con 0 y la cobertura queda en 85 % o más (AC-11)_
