# Plan: utils_instrument — bandas de precio y mejor precio posible

> Agregar `is_within_price_bands` y `get_best_possible_price` a `utils_instrument`, con las bandas en un TOML versionado y `get_tick_size` refactorizado a una función pura por precio. Appetite: M. Risk: medium.

## Approach

```mermaid
flowchart LR
    A["price_bands.toml + tick_sizes.toml"] --> B["Servicio: carga y valida al arrancar"]
    C["Matriz: get_instrument_type"] --> D["Servicio utils_instrument"]
    E["market-data: un get_latest"] --> D
    B --> D
    D --> F["Dominio puro: band_limits, best_level_price, lookup_tick, shift_by_tick"]
    F --> G["bool o Decimal | None"]
```

Se replica el patrón que ya usa la rama `feat/en-utils-instrument` para los ticks. Hay un TOML versionado en `backend/config/` que se lee con `tomllib` (`parse_float=Decimal`), se valida con funciones puras de `app.domain` y se cachea por proceso. El `lifespan` lo carga al arrancar. El servicio orquesta Matriz y market data, y el dominio hace las cuentas en `Decimal`.

Según la Resolved Decision, `get_tick_size` pasa a ser una función **sincrónica y pura respecto de I/O** que recibe el tipo y el precio. Así `get_best_possible_price` calcula el tick con el precio de referencia que realmente usa. `get_best_possible_price` hace **una sola** llamada a `get_latest` y de ese snapshot saca la punta del libro y el fallback de precio base. La lógica de `get_base_price` se divide en `_fetch_snapshot` y `_base_price_from_snapshot`, que la propia `get_base_price` sigue componiendo con el mismo comportamiento.

Alternativas descartadas:
- Llamar a `get_base_price` por separado en el fallback: hace una segunda llamada HTTP y puede leer un snapshot distinto del que se usó para el libro.
- Bandas escritas en el código: lo prohíbe US-2.
- Mantener `get_tick_size(symbol, side)` asíncrona y agregar otra función: lo descarta la Resolved Decision y dejaría dos APIs para lo mismo.

## Affected files

Las referencias de línea son de la rama `feat/en-utils-instrument` (commit `154c532`), de la que parte esta feature.

| File | Change |
|---|---|
| `backend/config/price_bands.toml` | **Nuevo.** `version`, `[bandas]` (`renta_variable = "5.00"`, `renta_fija = "3.00"`), `[asignacion]` con los 8 `InstrumentType` (AC-4, AC-9, AC-10, AC-11) |
| `backend/app/domain/price_bands.py` | **Nuevo.** `PriceBandsConfig`, `PriceBandsConfigError`, `parse_price_bands_config`, `band_limits`, `is_price_within_band` (AC-2, AC-3, AC-5, AC-8, AC-10) |
| `backend/app/domain/best_price.py` | **Nuevo.** `is_valid_price`, `best_level_price`, `shift_by_tick` (AC-12, AC-13, AC-14, AC-19, AC-20) |
| `backend/app/domain/tick_size.py:61` | Se reutiliza `to_config_decimal` desde `price_bands.py`. `Side` (`:16`), `resolve_table` (`:250`) y `lookup_tick` (`:282`) quedan sin cambios |
| `backend/app/core/config.py:21` | `DEFAULT_PRICE_BANDS_FILE` junto a `DEFAULT_TICK_SIZES_FILE` |
| `backend/app/core/config.py:60` | `price_bands_file: Path = DEFAULT_PRICE_BANDS_FILE` en `Settings` (AC-9) |
| `.env.example:53` | Bloque comentado `# PRICE_BANDS_FILE=/app/config/price_bands.toml` debajo de `TICK_SIZES_FILE` |
| `backend/app/services/utils_instrument.py:163` | `get_base_price` dividida en `_fetch_snapshot` y `_base_price_from_snapshot`, sin cambio de comportamiento |
| `backend/app/services/utils_instrument.py:199` | `PriceBandsConfigLoadError`, `load_price_bands_config`, `get_price_bands_config` (AC-9, AC-10) |
| `backend/app/services/utils_instrument.py:232` | `get_tick_size` pasa a `def get_tick_size(symbol, instrument_type, side, price, *, tick_sizes=None) -> Decimal`, sin I/O (Resolved Decision) |
| `backend/app/services/utils_instrument.py` (final) | Nuevas `is_within_price_bands` (AC-1 a AC-8) y `get_best_possible_price` (AC-12 a AC-20) |
| `backend/app/main.py:41` | El `lifespan` carga `get_price_bands_config()` y loguea `price_bands_loaded` (AC-10) |
| `backend/pyproject.toml:134` | Se agrega `"market_data_client"` a `forbidden_modules` del contrato «Dominio puro» (NFR) |
| `backend/tests/test_price_bands_domain.py` | **Nuevo.** Parseo y límites de banda, con Hypothesis (AC-2, AC-3, AC-5, AC-10) |
| `backend/tests/test_best_price_domain.py` | **Nuevo.** Punta del libro y desplazamiento por tick (AC-12, AC-13, AC-14, AC-19, AC-20) |
| `backend/tests/test_price_bands_config_file.py` | **Nuevo.** El TOML versionado contra el Anexo, carga desde disco y recarga (AC-4, AC-9, AC-10, AC-11) |
| `backend/tests/test_config.py:44` | Default y override de `PRICE_BANDS_FILE`, y que esté documentada en `.env.example` |
| `backend/tests/test_utils_instrument_service.py:465` | Se adaptan los tests de `get_tick_size` a la firma nueva y se agregan los de `is_within_price_bands` y `get_best_possible_price` (AC-1, AC-6, AC-7, AC-8, AC-12 a AC-18) |
| `backend/CLAUDE.md:75` | Línea sobre `config/price_bands.toml`, igual que la de ticks |
| `CHANGELOG.md:9` | Entrada en `[Unreleased]`, incluido el cambio de firma de `get_tick_size` |

`backend/Dockerfile` y `docker-compose.dev.yml` no cambian: en la rama base ya copian y montan `backend/config/` entero.

## Backend changes

### Archivo de configuración — `backend/config/price_bands.toml`

```toml
# Bandas de precio por tipo de instrumento.
# Fuente: Anexo de la Circular BYMA N° 3569, versión 08-09-2025, sección «Bandas de Precio»
# (byma-docs/BYMA-CIR3569-Anexo_tick_size.pdf).
#
# Cada banda es un porcentaje sobre el precio base (último operado, si no apertura,
# si no cierre anterior). Se aceptan precios en [base × (1 − pct/100), base × (1 + pct/100)],
# límites incluidos. Escribí el porcentaje entre comillas y con punto decimal: "5.00".
# Tiene que ser mayor que 0 y menor que 100.
#
# Después de editar este archivo, reiniciá el backend.

version = "BYMA-CIR3569-2025-09-08"

[bandas]
renta_variable = "5.00"
renta_fija = "3.00"

# Cada InstrumentType va a una banda de [bandas] o a "sin_banda" (no se restringe el precio).
# Tienen que figurar TODOS los tipos: uno nuevo sin decidir hace fallar el arranque.
[asignacion]
ACCION = "renta_variable"
CEDEAR = "renta_variable"
BONO = "renta_fija"
OBLIGACION_NEGOCIABLE = "renta_fija"
LETRA = "renta_fija"
FUTURO = "sin_banda"              # no está en el Anexo BYMA (mercado ROFX/A3)
OPCION_SOBRE_ACCION = "sin_banda"
OPCION_SOBRE_FUTURO = "sin_banda"
```

### Dominio — `backend/app/domain/price_bands.py` (nuevo)

```python
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Final

from app.domain.utils_instrument import InstrumentType

NO_BAND: Final = "sin_banda"
_TOP_LEVEL_KEYS: Final = frozenset({"version", "bandas", "asignacion"})
_MIN_PCT: Final = Decimal(0)    # excluido
_MAX_PCT: Final = Decimal(100)  # excluido


class PriceBandsConfigError(ValueError):
    """Config de bandas inválida. `location` nombra la clave (`bandas.renta_fija`, `asignacion.BONO`)."""

    def __init__(self, location: str, reason: str) -> None: ...
    location: str
    reason: str


@dataclass(frozen=True, slots=True)
class PriceBandsConfig:
    version: str
    bands: Mapping[str, Decimal]                        # MappingProxyType; 0 < pct < 100
    assignment: Mapping[InstrumentType, Decimal | None]  # MappingProxyType; None = "sin_banda"; todas las claves


def parse_price_bands_config(raw: Mapping[str, object]) -> PriceBandsConfig:
    """Valida el dict de `tomllib` (AC-10). Lanza `PriceBandsConfigError` en el primer problema."""


def band_limits(base: Decimal, pct: Decimal) -> tuple[Decimal, Decimal]:
    """(base × (1 − pct/100), base × (1 + pct/100)) en `DECIMAL_CONTEXT` (AC-2, AC-5)."""


def is_price_within_band(price: Decimal, base: Decimal, pct: Decimal) -> bool:
    """`lower <= price <= upper` (AC-2, AC-3). Precondición: `price` y `base` finitos y > 0."""
```

### Dominio — `backend/app/domain/best_price.py` (nuevo)

```python
from collections.abc import Iterable
from decimal import Decimal

from app.domain.tick_size import Side


def is_valid_price(value: Decimal | None) -> bool:
    """`False` para `None`, NaN, ±inf, cero o negativo (AC-14). Chequea `is_finite()` antes de comparar."""


def best_level_price(prices: Iterable[Decimal | None], side: Side) -> Decimal | None:
    """Mejor punta entre los precios válidos: `BUY` → el máximo (bids), `SELL` → el mínimo (asks).

    `None` si no hay ningún precio válido (AC-12, AC-13, AC-14). No asume que el libro venga ordenado.
    """


def shift_by_tick(reference: Decimal, tick: Decimal, side: Side) -> Decimal | None:
    """`BUY` → reference + tick; `SELL` → reference − tick; `None` si el resultado es <= 0 (AC-19, AC-20)."""
```

### Configuración — `backend/app/core/config.py`

```python
DEFAULT_PRICE_BANDS_FILE: Final = Path(__file__).resolve().parents[2] / "config" / "price_bands.toml"

class Settings(BaseSettings):
    ...
    # --- Tick size y bandas de precio ---
    tick_sizes_file: Path = DEFAULT_TICK_SIZES_FILE
    price_bands_file: Path = DEFAULT_PRICE_BANDS_FILE
```

`.env.example`:

```dotenv
# --- Bandas de precio (backend/config/price_bands.toml) ---
# Ruta a un archivo de bandas alternativo. Opcional; por defecto usa backend/config/price_bands.toml.
# PRICE_BANDS_FILE=/app/config/price_bands.toml
```

### Servicio — `backend/app/services/utils_instrument.py`

```python
# --- market data: get_base_price sin cambio de comportamiento ---
async def _fetch_snapshot(
    source: LatestMarketDataSource, symbol: str, market_id: str | None
) -> MarketDataSnapshot:
    """`get_latest(symbol=..., market_id=...)`. Lanza MarketDataUnavailableError (con el mismo log
    `base_price_fetch_failed`) o MarketDataSymbolNotFoundError."""

def _base_price_from_snapshot(snapshot: MarketDataSnapshot, symbol: str) -> Decimal:
    """LA.price → OP → CL.price; lanza BasePriceUnavailableError."""

async def get_base_price(
    source: LatestMarketDataSource, symbol: str, *, market_id: str | None = None
) -> Decimal:
    return _base_price_from_snapshot(await _fetch_snapshot(source, symbol, market_id), symbol)


# --- tick size: firma nueva (Resolved Decision), sin I/O ---
def _require_tick_table(config: TickSizeConfig, instrument_type: InstrumentType, symbol: str) -> TickTable:
    """`resolve_table` o TickSizeNotDefinedError("No hay tabla de ticks para {symbol!r} (tipo {type}).")."""

def get_tick_size(
    symbol: str,
    instrument_type: InstrumentType,
    side: Side,
    price: Decimal,
    *,
    tick_sizes: TickSizeConfig | None = None,
) -> Decimal:
    """Tick del rango donde cae `price` en la tabla de `instrument_type` (Panel líder según `symbol`)."""


# --- bandas: carga ---
class PriceBandsConfigLoadError(RuntimeError):
    """Mensaje: "{path}: {location}: {reason}" (AC-10)."""

def load_price_bands_config(path: Path) -> PriceBandsConfig: ...

@functools.cache
def get_price_bands_config() -> PriceBandsConfig:
    return load_price_bands_config(get_settings().price_bands_file)


# --- funciones nuevas ---
async def is_within_price_bands(  # noqa: PLR0913 — fuentes, símbolo, precio y overrides
    instrument_source: InstrumentDetailSource,
    market_data_source: LatestMarketDataSource,
    symbol: str,
    price: Decimal,
    *,
    market_id: MarketId = DEFAULT_MARKET_ID,
    market_data_market_id: str | None = None,
    price_bands: PriceBandsConfig | None = None,
    cache: InstrumentTypeCache = _default_cache,
) -> bool: ...

async def get_best_possible_price(  # noqa: PLR0913
    instrument_source: InstrumentDetailSource,
    market_data_source: LatestMarketDataSource,
    symbol: str,
    side: Side,
    *,
    market_id: MarketId = DEFAULT_MARKET_ID,
    market_data_market_id: str | None = None,
    tick_sizes: TickSizeConfig | None = None,
    cache: InstrumentTypeCache = _default_cache,
) -> Decimal | None: ...
```

Las fuentes se inyectan como primer y segundo argumento, igual que en `get_tick_size`, `get_instrument_type` y `get_base_price`. Así los tests usan dobles sin red. Desde el punto de vista del negocio, el contrato sigue siendo `(symbol, price)` y `(symbol, side)`.

### Arranque — `backend/app/main.py`

```python
price_bands = get_price_bands_config()
logger.info("price_bands_loaded", version=price_bands.version, file=str(settings.price_bands_file))
```

Va después de `tick_sizes_loaded` (`:42`) y antes de `build_engine`.

### Import-linter — `backend/pyproject.toml`

```toml
forbidden_modules = ["fastapi", "sqlalchemy", "httpx", "matriz_client", "market_data_client"]
```

### API HTTP / OpenAPI / Frontend

Sin cambios (Out of Scope). `backend/openapi.json` y `frontend/src/api/generated/` no se tocan.

## Key implementation details

- **Rama base.** La rama de la feature se crea desde `feat/en-utils-instrument`, porque `get_base_price`, `get_tick_size`, `tick_size.py` y `tick_sizes.toml` todavía no están en `main`. El PR apunta a `main` después de que se mergee esa rama, o a esa rama mientras tanto.
- **`is_within_price_bands`, en orden:**
  1. Si `not price.is_finite() or price <= 0`, devuelve `False` sin llamar a ninguna fuente (AC-6). `is_finite()` va primero, porque comparar un NaN de `Decimal` lanza `InvalidOperation`.
  2. Toma `config = price_bands or get_price_bands_config()`.
  3. Llama a `instrument_type = await get_instrument_type(...)`. Si falla, el error se propaga (AC-7).
  4. Toma `pct = config.assignment[instrument_type]`. Si es `None` (`sin_banda`), devuelve **`True`** sin consultar market data (Resolved Decision, que reemplaza el `DomainError` de AC-8).
  5. Llama a `base = await get_base_price(...)`. Si falla, el error se propaga (AC-7). El precio base se usa tal cual, sin `should_divide_price_by_100` (AC-5).
  6. Devuelve `is_price_within_band(price, base, pct)` (AC-1 a AC-4).
- **Límites de banda.** Se calculan con `localcontext(DECIMAL_CONTEXT)`: `factor = pct / Decimal(100)`, `lower = base * (1 - factor)`, `upper = base * (1 + factor)`. No se redondean al tick ni se cuantizan (AC-5). Ejemplos: `ACCION` con base `1000` da `[950.00, 1050.00]`, acepta `1050` y rechaza `1050.01`. `BONO` con base `100` da `[97.00, 103.00]`, acepta `97` y rechaza `96.99` (AC-4).
- **Validación del TOML de bandas (AC-10).** Cada caso lanza `PriceBandsConfigError(location, reason)`:
  - `version` falta o es un texto vacío: `location="version"`.
  - Falta `[bandas]`, `[bandas]` está vacía o un porcentaje no es decimal finito: se reutiliza `to_config_decimal`, convirtiendo su `TickSizeConfigError` en `PriceBandsConfigError` con la misma `location`.
  - Un porcentaje es `<= 0` o `>= 100`: `location="bandas.<nombre>"`.
  - Falta `[asignacion]`, tiene una clave que no es `InstrumentType` (`asignacion.<X>`, "tipo desconocido"), le falta un miembro (`asignacion.<X>`, "falta") o tiene un valor que no es una banda ni `"sin_banda"`.
  - Hay una clave de primer nivel desconocida.

  `load_price_bands_config` envuelve los errores de lectura, de TOML inválido y de validación en `PriceBandsConfigLoadError("{path}: {location}: {reason}")`. Nunca devuelve una configuración parcial.
- **`get_best_possible_price`, en orden:**
  1. Toma `config = tick_sizes or get_tick_size_config()`.
  2. Llama a `instrument_type = await get_instrument_type(...)`. Si falla, el error se propaga, `UnclassifiedInstrumentError` incluido (AC-18).
  3. Llama a `_require_tick_table(config, instrument_type, symbol)` **antes** de consultar market data. Si no hay tabla, lanza `TickSizeNotDefinedError` aunque el libro esté vacío (AC-18).
  4. Obtiene `snapshot = await _fetch_snapshot(...)`. `MarketDataUnavailableError` se propaga (AC-17). Con `MarketDataSymbolNotFoundError` devuelve `None` (AC-16).
  5. Toma `levels = snapshot.market_data.BI` si `side == "BUY"`, y si no `snapshot.market_data.OF`. Calcula `reference = best_level_price((to_decimal(l.price) for l in levels), side)` (AC-12, AC-13, AC-14).
  6. Si `reference is None`, intenta `reference = _base_price_from_snapshot(snapshot, symbol)` (AC-15). Con `BasePriceUnavailableError` devuelve `None` (AC-16).
  7. Calcula `tick = get_tick_size(symbol, instrument_type, side, reference, tick_sizes=config)`, con el tick del precio de referencia real (Resolved Decision).
  8. Devuelve `shift_by_tick(reference, tick, side)`, que es `None` si en `SELL` el resultado queda `<= 0` (AC-19).
- **Semántica de `side` en el tick.** `BUY` sube el precio y `SELL` lo baja, la misma convención de `lookup_tick`. Si el bid cae justo en un límite de rango, `BUY` usa el tick del rango siguiente. Si el ask cae justo en un límite, `SELL` usa el del rango que termina ahí. Con un spread de un tick, el resultado puede igualar la punta contraria, y se devuelve igual (Resolved Decision).
- **Exactitud (AC-20).** Los precios del libro se convierten con `to_decimal` (`Decimal(str(x))`), y la suma y la resta se hacen en `DECIMAL_CONTEXT`. No se cuantiza: el resultado es `reference ± tick` exacto. No se redondea una referencia que no sea múltiplo del tick (Out of Scope).
- **Cambio de firma de `get_tick_size`.** Pasa de `async (instrument_source, market_data_source, symbol, side, ...)` a una función sincrónica `(symbol, instrument_type, side, price, *, tick_sizes=None)`. No hay callers fuera de los tests (verificado con `git grep`). Los tests de la feature anterior (AC-9 a AC-19 de `en-utils-instrument`) se reescriben con la firma nueva. El que probaba que «los errores de `get_base_price` se propagan» se mueve a `get_best_possible_price`.
- **Una sola llamada HTTP.** `get_best_possible_price` llama a `get_latest` una sola vez y sin `entries`. Con `entries=None`, la API devuelve todas las entradas, `BI` y `OF` incluidas. Hay un test que lo fija con el doble `FakeMarketData`.
- **Sin variables nuevas obligatorias.** `PRICE_BANDS_FILE` es opcional y va comentada en `.env.example`.

## Risks & rollback

| Risk | Mitigation | How to revert |
|---|---|---|
| La rama `feat/en-utils-instrument` cambia o se mergea con conflictos antes que esta | Se parte de su HEAD (`154c532`) y se rebasea sobre `main` cuando se mergee. El plan solo agrega código sobre sus archivos | Rebase o revert del PR de esta feature |
| El cambio de firma de `get_tick_size` rompe un consumidor | Hoy no hay consumidores fuera de los tests. mypy `strict` detecta cualquier llamada con la firma vieja. Se documenta en `CHANGELOG.md` | Revertir el commit de T6 |
| `get_latest` sin `entries` no trae `BI`/`OF` en producción | En ese caso la punta queda vacía y se usa el precio base (AC-15), así que no se inventa precio. Se puede verificar a mano contra el entorno de develop | Pasar `entries="BI,OF,LA,OP,CL"` en `_fetch_snapshot` |
| Un TOML de bandas mal editado impide arrancar el backend | Es lo que se busca (AC-10). El mensaje nombra el archivo y la clave, y `test_price_bands_config_file.py` corre en el gate | Restaurar `backend/config/price_bands.toml` con `git checkout` |
| `sin_banda` → `True` deja pasar un precio absurdo en futuros u opciones | Es una decisión explícita (Resolved Decision). Los controles de riesgo previos al envío siguen siendo responsabilidad de la capa de órdenes | Cambiar la asignación en el TOML, si en el futuro hay bandas para esos tipos |
| Comparar un `Decimal('NaN')` lanza `InvalidOperation` | `is_valid_price` y la guarda de AC-6 chequean `is_finite()` antes de comparar. Hay tests con `Decimal("NaN")`, `Decimal("sNaN")` y `Decimal("Infinity")` | — |

## Verification

Todo se prueba con `scripts/gate.sh backend full`, que corre ruff, mypy, lint-imports, pytest con cobertura de 85 % o más y verify-guards. No hay cambios de UI, de migraciones ni de contrato, así que no corresponden `e2e`, `migrations` ni la regeneración de OpenAPI.

| AC | Cómo se prueba |
|---|---|
| AC-1 | `test_utils_instrument_service.py`: los dobles registran una llamada a `get_instrument_detail` y una a `get_latest`, y el porcentaje sale de la `PriceBandsConfig` inyectada |
| AC-2 | `test_price_bands_domain.py`: precios justo en `lower` y en `upper`, y apenas adentro, devuelven `True`. Además, una propiedad de Hypothesis: `lower <= p <= upper` equivale a `True` |
| AC-3 | `test_price_bands_domain.py`: `lower − 0.01` y `upper + 0.01` (y `±Decimal("1e-8")`) devuelven `False` |
| AC-4 | `test_price_bands_config_file.py`: el TOML versionado carga 5,00 para `ACCION`/`CEDEAR` y 3,00 para `BONO`/`OBLIGACION_NEGOCIABLE`/`LETRA`. Se prueban los ejemplos 1050 / 1050,01 y 97 / 96,99 |
| AC-5 | Test del servicio con `BONO` y base 100: se usa la banda sobre 100, no sobre 1. Test del dominio: `band_limits` devuelve `Decimal` exactos (`Decimal("950.00")`), y una búsqueda de `float(` en `price_bands.py` no encuentra nada |
| AC-6 | Test del servicio parametrizado con `0`, `-1`, `NaN`, `sNaN`, `Infinity` y `-Infinity`: devuelve `False` y los dobles registran 0 llamadas |
| AC-7 | Tests del servicio: `InstrumentNotFoundError`, `UnclassifiedInstrumentError`, `MarketDataUnavailableError`, `MarketDataSymbolNotFoundError` y `BasePriceUnavailableError` se propagan con `pytest.raises` |
| AC-8 | Según la Resolved Decision, `FUTURO`, `OPCION_SOBRE_ACCION` y `OPCION_SOBRE_FUTURO` devuelven `True` con cualquier precio válido, sin llamar a `get_latest` |
| AC-9 | `test_price_bands_config_file.py`: escribe un TOML en `tmp_path`, apunta `PRICE_BANDS_FILE`, limpia `get_settings` y `get_price_bands_config` (el «reinicio») y comprueba el valor nuevo. `test_config.py` prueba el default y el override |
| AC-10 | `test_price_bands_domain.py`: un caso parametrizado por cada clave inválida (falta, no decimal, `0`, `100`, `-1`, `NaN`, tipo desconocido, miembro faltante, banda inexistente). `test_price_bands_config_file.py`: archivo inexistente y TOML roto, con el mensaje que nombra la ruta y la clave |
| AC-11 | `test_price_bands_config_file.py` carga `DEFAULT_PRICE_BANDS_FILE` y lo compara con la transcripción independiente del Anexo, y corre en `scripts/gate.sh backend full` |
| AC-12 | `test_best_price_domain.py` (`best_level_price` devuelve el máximo con bids desordenados) y test del servicio: bids `[100, 101.5]`, tick de la tabla y resultado `101.5 + tick` |
| AC-13 | Igual para `SELL`: asks desordenados, se toma el mínimo y se resta el tick |
| AC-14 | `test_best_price_domain.py`: niveles `None`, `NaN`, `Infinity`, `0` y `-5` se ignoran. Un libro con solo niveles inválidos va al fallback (servicio) |
| AC-15 | Test del servicio: `BI=[]` con `LA=100` devuelve `100 + tick(100, BUY)`, y `OF=[]` con `OP` devuelve `OP − tick` |
| AC-16 | Tests del servicio: libro vacío y sin `LA`/`OP`/`CL` devuelve `None`. Sin fila para el símbolo también devuelve `None` |
| AC-17 | Test del servicio: `get_latest` lanza `MarketDataError` o `httpx.ConnectError`, y `get_best_possible_price` lanza `MarketDataUnavailableError` |
| AC-18 | Tests del servicio: `FUTURO` lanza `TickSizeNotDefinedError` sin llamar a `get_latest`. Con un CFI desconocido lanza `UnclassifiedInstrumentError` |
| AC-19 | `test_best_price_domain.py`: `shift_by_tick(Decimal("0.001"), Decimal("0.001"), "SELL")` y referencia menor que el tick devuelven `None`. Hay un test del servicio equivalente |
| AC-20 | `test_best_price_domain.py`, con Hypothesis: `(result − reference) == ±tick` exacto, `isinstance(result, Decimal)` y `(result − reference) % tick == 0` |
| NFR (dominio puro) | `uv run lint-imports` con `market_data_client` agregado a «Dominio puro» |

## Tasks

### Wave 1
- [ ] T1: Crear `backend/app/domain/price_bands.py` (`PriceBandsConfig`, `PriceBandsConfigError`, `parse_price_bands_config`, `band_limits`, `is_price_within_band`) con `backend/tests/test_price_bands_domain.py` — _outcome: los límites y el parseo pasan los tests del dominio, con valores en el límite, apenas adentro y apenas afuera (AC-2, AC-3, AC-5, AC-10)_
- [ ] T2: Crear `backend/app/domain/best_price.py` (`is_valid_price`, `best_level_price`, `shift_by_tick`) con `backend/tests/test_best_price_domain.py` — _outcome: la mejor punta y el desplazamiento por tick devuelven `Decimal` exactos o `None` en los casos borde (AC-12, AC-13, AC-14, AC-19, AC-20)_
- [ ] T3: Agregar `backend/config/price_bands.toml`, `DEFAULT_PRICE_BANDS_FILE` y `Settings.price_bands_file` en `backend/app/core/config.py`, el bloque `PRICE_BANDS_FILE` en `.env.example` y sus tests en `backend/tests/test_config.py` — _outcome: `Settings().price_bands_file` apunta al TOML versionado por defecto y se puede cambiar por entorno (AC-4, AC-9)_
- [ ] T4: Agregar `"market_data_client"` a `forbidden_modules` del contrato «Dominio puro» en `backend/pyproject.toml` — _outcome: `uv run lint-imports` rechaza que `app.domain` importe `market_data_client` (NFR)_

### Wave 2 (depends on T1, T3)
- [ ] T5: Agregar `PriceBandsConfigLoadError`, `load_price_bands_config` y `get_price_bands_config` en `backend/app/services/utils_instrument.py`, cargarla en el `lifespan` de `backend/app/main.py` y crear `backend/tests/test_price_bands_config_file.py` — _outcome: el TOML versionado carga con los porcentajes del Anexo, y uno inválido o faltante corta el arranque nombrando archivo y clave (AC-4, AC-9, AC-10, AC-11)_

### Wave 3 (depends on T5)
- [ ] T6: Dividir `get_base_price` en `_fetch_snapshot` y `_base_price_from_snapshot`, y cambiar `get_tick_size` a `def get_tick_size(symbol, instrument_type, side, price, *, tick_sizes=None)` con `_require_tick_table`. Adaptar `backend/tests/test_utils_instrument_service.py` — _outcome: los tests existentes de `get_base_price` pasan sin cambios y los de `get_tick_size` pasan con la firma nueva (Resolved Decision, AC-18)_

### Wave 4 (depends on T5, T6)
- [ ] T7: Implementar `is_within_price_bands` en `backend/app/services/utils_instrument.py` con sus tests en `backend/tests/test_utils_instrument_service.py` — _outcome: devuelve `True` o `False` según la banda del tipo, `False` con precios no válidos sin consultar fuentes, `True` para tipos `sin_banda`, y propaga los errores (AC-1, AC-2, AC-3, AC-4, AC-5, AC-6, AC-7, AC-8)_

### Wave 5 (depends on T2, T6, T7)
- [ ] T8: Implementar `get_best_possible_price` en `backend/app/services/utils_instrument.py` con sus tests en `backend/tests/test_utils_instrument_service.py` — _outcome: devuelve la punta ± tick, el fallback al precio base, `None` cuando no hay precio o el `SELL` queda <= 0, y propaga los errores de red, tick y clasificación (AC-12, AC-13, AC-14, AC-15, AC-16, AC-17, AC-18, AC-19, AC-20)_

### Wave 6 (depends on T8)
- [ ] T9: Documentar `config/price_bands.toml` en `backend/CLAUDE.md`, agregar la entrada de `[Unreleased]` en `CHANGELOG.md` (incluido el cambio de firma de `get_tick_size`) y correr `scripts/gate.sh changed full` — _outcome: el gate full del backend sale con 0 y la cobertura queda en 85 % o más (AC-11)_

## Open Questions

- [ ] **AC-8 quedó obsoleto.** La Resolved Decision dice que los tipos sin banda devuelven `True`. El plan lo implementa así y lo prueba bajo AC-8. Conviene reescribir AC-8 en `requirements.md` para que la trazabilidad no muestre un criterio contradictorio.
- [ ] **Firma de `get_tick_size`.** La decisión pedía `get_tick_size(instrument_type, side, price)`. El plan agrega `symbol` como primer argumento porque `resolve_table` lo necesita para distinguir Panel líder de Panel general en `ACCION`. Si preferís otra forma (por ejemplo, pasar un flag `is_panel_lider`), hay que decidirlo antes de T6.
- [ ] **Una sola llamada HTTP.** El fallback de AC-15 reutiliza el snapshot ya traído, con la misma lógica de `get_base_price`, en lugar de llamar a `get_base_price` de nuevo. Revisalo si querés que el fallback consulte un snapshot fresco.
- [ ] **Base del PR.** ¿Este PR apunta a `feat/en-utils-instrument` o espera a que esa rama se mergee en `main`?

## Critical Decisions

### Critical Decision — T1: Parseo del porcentaje sin `to_config_decimal`
- **What**: `price_bands.py` valida el porcentaje con un helper propio (`_to_pct`, misma semántica que `to_config_decimal`: `str`/`int` sí; `float`, `bool`, NaN e ±inf no) y lanza `PriceBandsConfigError` directamente, en lugar de reutilizar `to_config_decimal` y convertir su `TickSizeConfigError`. Además, `sin_banda` se rechaza como nombre dentro de `[bandas]` (`bandas.sin_banda`, «nombre reservado»).
- **Why**: el workspace está en `main`, donde `app/domain/tick_size.py` no existe; depender de él rompía T1. El nombre reservado evita que una banda llamada `sin_banda` sea ambigua con la marca de «sin banda».
- **Affects**: `backend/app/domain/price_bands.py`, `backend/tests/test_price_bands_domain.py`. Cuando se integre `tick_size.py`, se puede unificar con `to_config_decimal` sin cambiar el comportamiento.

### Critical Decision — T6: Tests de propagación de `get_tick_size` eliminados
- **What**: se borraron `test_propagates_instrument_type_errors` y `test_propagates_base_price_errors`, y los helpers `cfi_for` y `make_md_detail` de `test_utils_instrument_service.py`, porque `get_tick_size` ya no llama a `get_instrument_type` ni a `get_base_price`. El test de AC-18 pasó a llamarse `test_type_without_table_raises` (ya no hay market data que verificar).
- **Why**: con la firma sincrónica sin I/O esos tests no tienen nada que probar; la propagación se prueba sobre `get_best_possible_price`.
- **Affects**: T8 (tests de `get_best_possible_price`) tiene que cubrir la propagación de errores de tipo y de market data, y recrear un helper para armar el detalle por `InstrumentType` si lo necesita.
