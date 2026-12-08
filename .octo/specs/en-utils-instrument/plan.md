# Plan: utils_instrument — precio base y tick size configurable

> Agregar `get_base_price` y `get_tick_size` a `utils_instrument`, con los ticks del Anexo BYMA N° 3569 en un TOML versionado y una búsqueda pura en `app.domain`. Appetite: M. Risk: medium.

## Approach

```mermaid
flowchart LR
    A["backend/config/tick_sizes.toml"] -->|"tomllib + parse_float=Decimal"| B["load_tick_size_config (services)"]
    B -->|"parse_tick_size_config: valida"| C["TickSizeConfig (domain, inmutable)"]
    D["get_latest (market-data-client)"] --> E["get_base_price: LA, OP, CL"]
    F["get_instrument_type (matriz-client + caché)"] --> G["get_tick_size(symbol, side)"]
    E --> G
    C -->|"resolve_table + lookup_tick (puro)"| G
```

Se separa en tres piezas con fronteras que ya existen en el repo: (1) un **módulo de dominio puro** `app/domain/tick_size.py` con los tipos inmutables de la tabla, la validación del dict ya parseado (`parse_tick_size_config`), la elección de tabla por tipo y símbolo y la búsqueda del tick por precio y `side`; (2) el **servicio** `app/services/utils_instrument.py`, que lee el TOML del disco (`tomllib`, librería estándar), consulta `market-data-client` con `get_latest(symbol=...)` para el precio base y compone `get_instrument_type` + `get_base_price` + la búsqueda; (3) **arranque fail-fast**: el `lifespan` carga la configuración y el backend no arranca si el archivo es inválido. Cada rango del TOML se declara solo con su límite superior (`hasta`) en orden creciente, así la tabla es contigua desde 0 por construcción y «superpuesto» o «con huecos» se reducen a «límites no estrictamente crecientes» o «rango abierto que no es el último». Alternativas descartadas: leer el TOML desde `app.domain` (rompe la regla de dominio sin I/O); usar `get_market_data` paginado como en `list_market_data` (trae todo el catálogo para un solo símbolo); declarar rangos con `desde` y `hasta` explícitos (permite huecos y superposiciones que después hay que detectar, en lugar de impedirlas); persistir la tabla en PostgreSQL (fuera de alcance).

## Affected files

| File | Change |
|---|---|
| `backend/config/tick_sizes.toml` | **Nuevo.** Tablas del Anexo BYMA N° 3569 (08-09-2025), asignación de cada `InstrumentType` a tabla o `"sin_tabla"`, lista de símbolos de Panel líder (AC-13, AC-15, AC-20). |
| `backend/app/domain/tick_size.py` | **Nuevo.** `Side`, `TickRange`, `TickTable`, `TickSizeConfig`, `TickSizeConfigError`, `parse_tick_size_config`, `resolve_table`, `lookup_tick`, `extract_ticker` (AC-10 a AC-12, AC-15 a AC-18). |
| `backend/app/domain/errors.py:17` | Nuevos `MarketDataSymbolNotFoundError` (404), `BasePriceUnavailableError` (422) y `TickSizeNotDefinedError` (422), subclases de `DomainError`; se reutiliza `MarketDataUnavailableError` (502) para AC-7 (AC-5, AC-6, AC-7, AC-18). |
| `backend/app/domain/market_data.py:22` | Se reutiliza `to_decimal` (vía `str`, descarta NaN/inf) sin cambios (AC-8). |
| `backend/app/services/utils_instrument.py:21` | Nuevos `LatestMarketDataSource`, `get_base_price`, `load_tick_size_config`, `get_tick_size_config`, `get_tick_size` (AC-1 a AC-9, AC-14, AC-16, AC-19). |
| `backend/app/core/config.py:21` | `DEFAULT_TICK_SIZES_FILE` y campo `tick_sizes_file: Path` en `Settings` (AC-14). |
| `backend/app/main.py:26` | El `lifespan` llama a `get_tick_size_config()` al arrancar: archivo inválido ⇒ el backend no arranca (AC-16). |
| `.env.example` | Variable opcional `TICK_SIZES_FILE`, comentada, con comentario (AC-14). |
| `backend/Dockerfile:30` | `COPY config ./config` en `dev` y `builder`; `COPY --from=builder /app/config ./config` en `prod` (AC-14). |
| `docker-compose.dev.yml:47` | Montaje `./backend/config:/app/config:ro` junto a `./backend/app:/app/app` para editar el TOML sin rebuild (AC-14). |
| `backend/tests/test_tick_size_domain.py` | **Nuevo.** Validación del dict, elección de tabla y búsqueda con límites ±1 tick para ambos lados (AC-10 a AC-13, AC-15 a AC-18). |
| `backend/tests/test_tick_size_config_file.py` | **Nuevo.** Carga del TOML versionado real, cobertura de `InstrumentType`, valores del Anexo, archivo faltante o inválido (AC-13, AC-14, AC-16, AC-17, AC-20). |
| `backend/tests/test_utils_instrument_service.py:1` | Tests de `get_base_price` y `get_tick_size` con dobles de prueba (AC-1 a AC-9, AC-19). |
| `backend/tests/test_config.py` | Default y override de `TICK_SIZES_FILE` (AC-14). |
| `backend/CLAUDE.md` | Una línea sobre dónde vive la tabla de ticks y cómo se actualiza. |

## Backend changes

No hay cambios en el frontend, en la API HTTP (`openapi.json`) ni en la base de datos.

### Archivo de configuración — `backend/config/tick_sizes.toml`

Los valores van **entre comillas** (strings decimales); el loader además usa `parse_float=Decimal` para que un número sin comillas tampoco pase por `float` (AC-17). Cada rango declara su límite superior incluido (`hasta`); el inferior es el `hasta` del rango anterior, excluido (0 para el primero). Solo el último rango omite `hasta` (abierto, «mayor a X») (AC-15).

```toml
# Alteración mínima de precio (tick size) por tipo de instrumento y rango de precio.
# Fuente: Anexo de la Circular BYMA N° 3569, versión 08-09-2025,
# sección «Alteración mínima de las órdenes» (byma-docs/BYMA-CIR3569-Anexo_tick_size.pdf).
#
# Cómo leer cada tabla: los rangos van en orden creciente. Cada uno vale para precios
# «mayores al `hasta` del rango anterior y hasta su propio `hasta`, inclusive».
# El último rango no lleva `hasta`: vale para cualquier precio mayor.
# Escribí los números entre comillas y con punto decimal: "0.001", "2.50".
#
# Renta fija: los rangos se expresan sobre el precio cada 100 nominales, la misma escala
# en que la market data publica LA, OP y CL. NO se divide el precio por 100.
#
# Después de editar este archivo, reiniciá el backend.

version = "BYMA-CIR3569-2025-09-08"

# Cada tipo de instrumento (InstrumentType) va a una tabla de [tablas] o a "sin_tabla".
# Tienen que figurar TODOS los tipos: uno nuevo sin decidir hace fallar el arranque.
[asignacion]
BONO = "renta_fija"
OBLIGACION_NEGOCIABLE = "renta_fija"
LETRA = "letras"
CEDEAR = "panel_lider"
ACCION = "panel_general"          # salvo los símbolos de [panel_lider]
FUTURO = "sin_tabla"              # no está en el Anexo BYMA (mercado ROFX/A3)
OPCION_SOBRE_ACCION = "sin_tabla"
OPCION_SOBRE_FUTURO = "sin_tabla"

# Acciones del Panel líder: usan la tabla `tabla` en lugar de la de [asignacion].ACCION.
# Composición vigente publicada por BYMA; ticker sin plazo (GGAL, no "GGAL - 48hs").
[panel_lider]
tabla = "panel_lider"
simbolos = [
  "ALUA", "BBAR", "BMA", "BYMA", "CEPU", "COME", "CRES", "EDN", "GGAL", "IRSA",
  "LOMA", "METR", "PAMP", "SUPV", "TECO2", "TGNO4", "TGSU2", "TRAN", "TXAR", "VALO", "YPFD",
]

# Renta Fija (excepto NOBAC, LEBAC y Letras del Tesoro)
[[tablas.renta_fija]]
hasta = "50"
tick = "0.001"
[[tablas.renta_fija]]
hasta = "100"
tick = "0.01"
[[tablas.renta_fija]]
hasta = "500"
tick = "0.05"
[[tablas.renta_fija]]
hasta = "1000"
tick = "0.10"
[[tablas.renta_fija]]
hasta = "5000"
tick = "0.50"
[[tablas.renta_fija]]
hasta = "10000"
tick = "1.00"
[[tablas.renta_fija]]
hasta = "50000"
tick = "5.00"
[[tablas.renta_fija]]
tick = "10.00"

# NOBAC, LEBAC y Letras del Tesoro: un único rango para cualquier precio.
[[tablas.letras]]
tick = "0.001"

# Renta Variable – Panel líder y CEDEARs
# hasta 1 → 0.001 · 5 → 0.005 · 50 → 0.01 · 100 → 0.10 · 500 → 0.25 · 1000 → 0.50
# · 2500 → 1.00 · 5000 → 2.50 · 10000 → 5.00 · 25000 → 10.00 · 50000 → 20.00 · más → 25.00
[[tablas.panel_lider]]
hasta = "1"
tick = "0.001"
# … (un bloque por rango, en el orden de la línea de arriba)
[[tablas.panel_lider]]
tick = "25.00"

# Renta Variable – Panel general
# hasta 1 → 0.001 · 5 → 0.005 · 10 → 0.01 · 25 → 0.05 · 50 → 0.10 · 100 → 0.20 · 400 → 0.50
# · 800 → 1.00 · 1000 → 2.50 · 5000 → 5.00 · 10000 → 10.00 · 25000 → 25.00 · más → 50.00
[[tablas.panel_general]]
hasta = "1"
tick = "0.001"
# … (un bloque por rango)
[[tablas.panel_general]]
tick = "50.00"
```

El executor escribe **todos** los bloques de `panel_lider` (12) y `panel_general` (13); los `# …` de arriba solo abrevian el plan.

### Dominio — `backend/app/domain/tick_size.py` (puro, sin I/O)

```python
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Final, Literal

from app.domain.utils_instrument import InstrumentType

Side = Literal["BUY", "SELL"]
"""Mismos valores que `matriz_client.types.Side`; se redeclara porque el dominio no importa matriz_client."""

NO_TABLE: Final = "sin_tabla"


class TickSizeConfigError(ValueError):
    """Configuración de ticks inválida. `location` nombra la tabla o el rango (AC-16)."""

    def __init__(self, location: str, reason: str) -> None: ...
    location: str
    reason: str


@dataclass(frozen=True, slots=True)
class TickRange:
    upper: Decimal | None  # incluido; None = abierto (último rango)
    tick: Decimal          # > 0


@dataclass(frozen=True, slots=True)
class TickTable:
    name: str
    ranges: tuple[TickRange, ...]  # ≥ 1; `upper` estrictamente creciente; solo el último es None


@dataclass(frozen=True, slots=True)
class TickSizeConfig:
    version: str
    tables: Mapping[str, TickTable]                     # MappingProxyType
    assignment: Mapping[InstrumentType, str | None]     # None = "sin_tabla"; todas las claves presentes
    panel_lider_table: str
    panel_lider_symbols: frozenset[str]


def parse_tick_size_config(raw: Mapping[str, object]) -> TickSizeConfig:
    """Valida el dict que devuelve `tomllib` y arma la config inmutable (AC-15, AC-16, AC-17, AC-20).

    Lanza `TickSizeConfigError` en el primer problema; nunca devuelve una config parcial.
    """


def to_config_decimal(value: object, location: str) -> Decimal:
    """`str` → `Decimal(str)`; `int` (no `bool`) → `Decimal(int)`; `Decimal` → tal cual.
    `float`, `bool`, NaN, ±inf o string no decimal → `TickSizeConfigError` (AC-16, AC-17)."""


def extract_ticker(symbol: str) -> str:
    """Ticker de un símbolo de Matriz: `"MERV - XMEV - GGAL - 48hs"` → `"GGAL"`;
    `"GGAL - 48hs"` → `"GGAL"`; `"GGAL"` → `"GGAL"`."""


def resolve_table(
    config: TickSizeConfig, instrument_type: InstrumentType, symbol: str
) -> TickTable | None:
    """Tabla para el tipo; `ACCION` con ticker en `panel_lider_symbols` → `panel_lider_table`.
    `None` si el tipo está asignado a "sin_tabla" (AC-18)."""


def lookup_tick(table: TickTable, price: Decimal, side: Side) -> Decimal:
    """Tick del rango donde cae `price` (> 0).

    `side` es la DIRECCIÓN del desplazamiento del precio respecto del base, no la punta del libro:
    `BUY` = incremento, `SELL` = decremento. Solo importa cuando `price` es exactamente un `upper`:
    `SELL` devuelve el tick de ese rango (AC-11) y `BUY` el del rango siguiente (AC-12).
    Dentro de un rango, ambos lados devuelven lo mismo (AC-10).
    """
```

### Errores — `backend/app/domain/errors.py`

```python
class MarketDataSymbolNotFoundError(DomainError):
    """La market data no tiene una fila para el símbolo pedido (AC-6)."""
    status: ClassVar[int] = 404
    title: ClassVar[str] = "Símbolo sin market data"


class BasePriceUnavailableError(DomainError):
    """El símbolo no tiene último operado, apertura ni cierre anterior válidos (AC-5)."""
    status: ClassVar[int] = 422
    title: ClassVar[str] = "Precio base no disponible"


class TickSizeNotDefinedError(DomainError):
    """El tipo de instrumento no tiene tabla de ticks asignada (AC-18)."""
    status: ClassVar[int] = 422
    title: ClassVar[str] = "Tick size no definido"
```

`MarketDataUnavailableError` (502, ya existe) cubre AC-7.

### Configuración — `backend/app/core/config.py`

```python
DEFAULT_TICK_SIZES_FILE: Final = Path(__file__).resolve().parents[2] / "config" / "tick_sizes.toml"
# <repo>/backend/config/tick_sizes.toml en local; /app/config/tick_sizes.toml en la imagen.

class Settings(BaseSettings):
    ...
    tick_sizes_file: Path = DEFAULT_TICK_SIZES_FILE
```

```dotenv
# --- Tick size (backend/config/tick_sizes.toml) ---
# Ruta a un archivo de ticks alternativo. Opcional; por defecto usa backend/config/tick_sizes.toml.
# TICK_SIZES_FILE=/app/config/tick_sizes.toml
```

### Servicio — `backend/app/services/utils_instrument.py`

```python
from decimal import Decimal
from pathlib import Path
from market_data_client import MarketDataError, MarketDataSnapshot
from app.domain.tick_size import Side, TickSizeConfig


class LatestMarketDataSource(Protocol):
    """Lo que el servicio usa de `market_data_client.AsyncClient`; se reemplaza en tests."""

    async def get_latest(
        self, *, symbol: str, market_id: str | None = None, entries: str | None = None
    ) -> list[MarketDataSnapshot]: ...


async def get_base_price(
    source: LatestMarketDataSource, symbol: str, *, market_id: str | None = None
) -> Decimal:
    """Precio base: `LA.price`, si no `OP`, si no `CL.price` (AC-1 a AC-8)."""


def load_tick_size_config(path: Path) -> TickSizeConfig:
    """Lee `path` con `tomllib.load(f, parse_float=Decimal)` y valida con `parse_tick_size_config`.

    Archivo faltante, TOML inválido o `TickSizeConfigError` → `TickSizeConfigLoadError`
    con el mensaje `"{path}: {location}: {reason}"` (AC-16).
    """


class TickSizeConfigLoadError(RuntimeError):
    """El archivo de ticks no se pudo cargar; el mensaje nombra archivo, tabla o rango (AC-16)."""


@functools.cache
def get_tick_size_config() -> TickSizeConfig:
    """Config del proceso: `load_tick_size_config(get_settings().tick_sizes_file)` (AC-14)."""


async def get_tick_size(
    instrument_source: InstrumentDetailSource,
    market_data_source: LatestMarketDataSource,
    symbol: str,
    side: Side,
    *,
    market_id: MarketId = DEFAULT_MARKET_ID,
    market_data_market_id: str | None = None,
    tick_sizes: TickSizeConfig | None = None,
    cache: InstrumentTypeCache = _default_cache,
) -> Decimal:
    """Tick para desplazar el precio base en la dirección `side` (AC-9 a AC-19).

    `side` es la dirección del desplazamiento respecto del precio base (`BUY` sube,
    `SELL` baja), no la punta del libro. `tick_sizes=None` → `get_tick_size_config()`.
    """
```

### Arranque — `backend/app/main.py`

```python
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(settings.app_env, settings.log_level)
    tick_sizes = get_tick_size_config()          # falla ⇒ el backend no arranca (AC-16)
    logger.info("tick_sizes_loaded", version=tick_sizes.version, file=str(settings.tick_sizes_file))
    ...
```

### Docker

```dockerfile
FROM base AS dev
...
COPY app ./app
COPY config ./config

FROM base AS builder
...
COPY app ./app
COPY config ./config

FROM python:3.13-slim AS prod
...
COPY --from=builder /app/app ./app
COPY --from=builder /app/config ./config
```

```yaml
# docker-compose.dev.yml, servicio backend
      - ./backend/app:/app/app
      - ./backend/config:/app/config:ro   # editar ticks y reiniciar, sin rebuild (AC-14)
```

## Key implementation details

- **Orden de prioridad del precio base (AC-1 a AC-4).** Candidatos en orden: `to_decimal(md.LA.price)`, `to_decimal(md.OP)`, `to_decimal(md.CL.price)`. Un candidato es válido si no es `None` y `> 0`; `to_decimal` ya convierte NaN/±inf a `None` y usa `Decimal(str(x))` (AC-8). Se devuelve el primero válido, sin cuantizar ni dividir por 100.
- **Selección de la fila (AC-6).** `get_latest(symbol=symbol, market_id=market_id)`; se toma la primera fila con `snapshot.symbol == symbol` (y `snapshot.market_id == market_id` si se pasó `market_id`). Sin fila → `MarketDataSymbolNotFoundError(f"No hay market data para {symbol!r}.")`. Fila con `market_data is None` (fila «sin datos» con `note`) → se trata como sin precios → `BasePriceUnavailableError(f"{symbol!r} no tiene último operado, apertura ni cierre anterior.")` (AC-5).
- **Errores de la librería (AC-7).** `MarketDataError` y `httpx.HTTPError` → log `warning` `base_price_fetch_failed` con `symbol`, `error_type` y `status_code` (sin el mensaje, igual que `list_market_data`) y `raise MarketDataUnavailableError(UNAVAILABLE_DETAIL) from exc`. Se importa `UNAVAILABLE_DETAIL` de `app.services.market_data`.
- **Orden de llamadas en `get_tick_size` (AC-9, AC-19).** 1) `config = tick_sizes or get_tick_size_config()`; 2) `instrument_type = await get_instrument_type(instrument_source, symbol, market_id, cache=cache)`; 3) `table = resolve_table(config, instrument_type, symbol)`; si `None` → `TickSizeNotDefinedError(f"No hay tabla de ticks para {symbol!r} (tipo {instrument_type}).")` **sin** consultar market data (AC-18); 4) `price = await get_base_price(market_data_source, symbol, market_id=market_data_market_id)`; 5) `return lookup_tick(table, price, side)`. Ningún `try/except` en `get_tick_size`: los errores de los pasos 2 y 4 se propagan intactos (AC-19).
- **Mercados distintos.** `market_id` (default `"ROFX"`) es el de Matriz para `get_instrument_type`; `market_data_market_id` (default `None`) es el filtro de `market-data-client`. Se mantienen separados porque las dos librerías no comparten la convención (ver Open Questions).
- **Búsqueda (AC-10 a AC-12).** Recorre `table.ranges` en orden y devuelve el `tick` del primero que cumpla `upper is None or price < upper or (price == upper and side == "SELL")`. La validación garantiza que el último es abierto, así siempre hay resultado; si no, `AssertionError` (inalcanzable). `side` se compara con `match` + `assert_never` para que mypy detecte un valor nuevo.
- **Elección de tabla (resuelto en Requirements).** `ACCION` con `extract_ticker(symbol) in panel_lider_symbols` → `panel_lider_table`; cualquier otro `ACCION` → `assignment[ACCION]` (`panel_general`). Los demás tipos usan `assignment[type]`. `extract_ticker`: `parts = [p.strip() for p in symbol.split(" - ")]`; si `len(parts) >= 3 and parts[0] == "MERV"` → `parts[2]`; si no → `parts[0]`. Comparación exacta, sensible a mayúsculas.
- **Validación del TOML (AC-15 a AC-17, AC-20)**, en este orden, con `location` en el error:
  - `version`: string no vacío → `location="version"`.
  - `tablas`: tabla TOML no vacía; cada tabla es un array no vacío de rangos → `location="tablas.<nombre>"`.
  - Cada rango: claves solo `hasta` (opcional) y `tick` (obligatoria); `tick` decimal `> 0`; `hasta` decimal `> 0` → `location="tablas.<nombre>[<i>]"` (índice base 0).
  - `hasta` estrictamente creciente (un valor igual o menor = rangos superpuestos); solo el último rango sin `hasta`, y el último debe ser abierto (si no, hay hueco arriba del último límite) → `location="tablas.<nombre>[<i>]"`.
  - `asignacion`: exactamente las claves `InstrumentType.__members__` (falta una → `"asignacion.<TIPO>: falta"`; sobra una → `"asignacion.<CLAVE>: tipo desconocido"`); cada valor es `"sin_tabla"` o un nombre presente en `tablas`.
  - `panel_lider.tabla`: nombre presente en `tablas`; `panel_lider.simbolos`: lista de strings no vacíos (tras `strip`), sin duplicados → `location="panel_lider.simbolos[<i>]"`.
  - Claves de primer nivel desconocidas → error (evita typos silenciosos como `[asignasion]`).
- **Decimales exactos (AC-17).** `tomllib.load(f, parse_float=Decimal)`; `to_config_decimal` rechaza `bool` (subclase de `int`) y `float` explícitamente, y valida `is_finite()`. `"0.10"` se conserva como `Decimal("0.10")`; los tests comparan por valor (`==`).
- **Recarga (AC-14).** `get_tick_size_config` se cachea por proceso con `functools.cache`; un cambio en el TOML se toma al reiniciar. Los tests llaman a `get_tick_size_config.cache_clear()` en un fixture.
- **Escala renta fija.** No se llama a `should_divide_price_by_100` en ningún punto del flujo; un test de regresión con `BONO` a 75 devuelve `0.01` (Resolved Decisions).

## Risks & rollback

| Risk | Mitigation | How to revert |
|---|---|---|
| Un valor del TOML transcripto mal del Anexo devuelve un tick que el mercado rechaza. | `test_tick_size_config_file.py` fija cada rango de las cuatro tablas contra el Anexo (tabla paramétrica en el test, AC-13); revisión manual contra el PDF en el PR. | Corregir el valor en `backend/config/tick_sizes.toml` y reiniciar. |
| La lista de Panel líder queda desactualizada cuando BYMA cambia la composición. | Comentario en el TOML con la fuente; la lista se edita sin código (AC-14). Registrado en Open Questions. | Editar `panel_lider.simbolos` y reiniciar. |
| El formato de símbolo de Matriz no coincide con `extract_ticker` y una acción de Panel líder cae en Panel general. | Tests con `"MERV - XMEV - GGAL - 48hs"`, `"GGAL - 48hs"` y `"GGAL"`; Open Question para confirmar el formato real. | Ajustar `extract_ticker` (una función pura) o listar los símbolos completos. |
| `get_latest` usa una convención de `market_id` distinta de Matriz y no encuentra el símbolo. | Parámetro separado `market_data_market_id` (default `None`) y filtro solo por `symbol`. | Cambiar el default del parámetro. |
| El TOML no entra en la imagen y el backend no arranca en Docker. | `COPY config ./config` en los tres targets; el `lifespan` falla con un mensaje que nombra el archivo. | Revertir el commit del Dockerfile y del `lifespan`. |
| Un TOML inválido en producción impide arrancar. | Es el comportamiento pedido (AC-16); el gate del backend carga el archivo versionado en cada PR (AC-20). | `git revert` del cambio del TOML. |

Rollback general: la feature no tiene migraciones ni cambios de API; revertir el PR elimina el TOML, el módulo de dominio y las funciones nuevas sin efectos en datos.

## Verification

| AC | Cómo se prueba |
|---|---|
| AC-1 | `test_utils_instrument_service.py`: fake `get_latest` con `LA.price=1234.5`, `OP=1200.0`, `CL.price=1100.0` → `Decimal("1234.5")`, tipo `Decimal`. |
| AC-2 | `LA.price=None`, `OP=1200.0` → `Decimal("1200.0")`. |
| AC-3 | `LA.price=None`, `OP=None`, `CL.price=1100.0` → `Decimal("1100.0")`. |
| AC-4 | Paramétrico: `LA` en `None`, `nan`, `inf`, `-inf`, `0.0`, `-1.0` → cae a `OP`; ídem `OP` → cae a `CL`. |
| AC-5 | Los tres ausentes/ inválidos, y fila con `market_data=None` → `BasePriceUnavailableError`, `symbol` en `detail`, es `DomainError`. |
| AC-6 | `get_latest` devuelve `[]` o una fila de otro símbolo → `MarketDataSymbolNotFoundError` con el símbolo. |
| AC-7 | El fake lanza `MarketDataAPIError`, `MarketDataDecodeError` y `httpx.ConnectError` → `MarketDataUnavailableError`, `__cause__` preservado, log `base_price_fetch_failed` sin mensaje. |
| AC-8 | `LA.price=0.1` → `== Decimal("0.1")` (no `Decimal(0.1)`); `BONO` con base 75 → no se divide (ver AC-13). |
| AC-9 | `get_tick_size` con fakes que registran llamadas: se llama a `get_instrument_type` y a `get_latest` una vez cada uno y el tick sale de la config inyectada (una config de prueba con ticks distintos de los del Anexo). |
| AC-10 | `test_tick_size_domain.py`: para cada límite `L` y tick `t` del rango inferior, `L - t` → mismo tick para `BUY` y `SELL`; punto medio de cada rango ídem. |
| AC-11 | `price == L`, `SELL` → tick del rango que termina en `L` (Panel líder 100 → `0.10`). Docstring del test aclara que `side` es dirección. |
| AC-12 | `price == L`, `BUY` → tick del rango siguiente (Panel líder 100 → `0.25`); `L + tick_siguiente` → tick siguiente en ambos lados. |
| AC-13 | `test_tick_size_config_file.py` carga el TOML real y verifica cada rango de las cuatro tablas contra una tabla esperada transcripta del Anexo, más los ejemplos: `BONO` 75 → `0.01`; `LETRA` 99.5 → `0.001`; `CEDEAR` 3 → `0.005`; `ACCION` de Panel líder 30000 → `20.00`; `ACCION` no listada 30000 → `50.00`. Regresión `BONO` con `should_divide_price_by_100(BONO) is True` y base 75 → `0.01`. |
| AC-14 | Test con `tmp_path`: escribe un TOML, `monkeypatch.setenv("TICK_SIZES_FILE", ...)`, `get_settings.cache_clear()` y `get_tick_size_config.cache_clear()`; cambia un tick, limpia caché («reinicio») y obtiene el valor nuevo. `test_config.py`: default apunta a `backend/config/tick_sizes.toml`. |
| AC-15 | Dominio: tabla `letras` de un solo rango abierto → `0.001` para precios `0.0001`, `99.5`, `10^9`; último rango abierto de cada tabla devuelve su tick por encima del último límite. |
| AC-16 | Paramétrico sobre `parse_tick_size_config`/`load_tick_size_config`: archivo inexistente, TOML con sintaxis inválida, `tick="0"`, `tick="-1"`, `hasta` repetido o decreciente, rango abierto en el medio, último rango cerrado, `hasta="abc"`, `hasta=true`, tabla vacía, tabla asignada inexistente → error cuyo mensaje contiene la ruta del archivo y `tablas.<nombre>[<i>]` o la clave. Test de `lifespan` (`TestClient` con `TICK_SIZES_FILE` inválido) → el arranque lanza. |
| AC-17 | TOML con `tick = 0.1` sin comillas → `Decimal("0.1")` exacto; con `tick = "0.10"` → `Decimal("0.10")`; todos los valores cargados son `Decimal` (no `float`). |
| AC-18 | `FUTURO`, `OPCION_SOBRE_ACCION`, `OPCION_SOBRE_FUTURO` → `TickSizeNotDefinedError` con símbolo y tipo en `detail`; el fake de market data no se llama. |
| AC-19 | Fakes que lanzan `InstrumentNotFoundError`, `UnclassifiedInstrumentError`, `PrimaryAPIError`, `BasePriceUnavailableError` y `MarketDataUnavailableError` → `get_tick_size` propaga la misma instancia (`is`). |
| AC-20 | `test_tick_size_config_file.py` corre en `scripts/gate.sh backend full` (pytest): carga el archivo versionado sin errores y verifica `set(config.assignment) == set(InstrumentType)`; test de dominio: una `asignacion` sin un miembro → `TickSizeConfigError` con `asignacion.<TIPO>`. |
| Panel líder (Resolved Decisions) | `simbolos` vacío como string, con espacios o duplicado → `TickSizeConfigError`; `"MERV - XMEV - GGAL - 48hs"` → Panel líder, `"MERV - XMEV - HAVA - 48hs"` → Panel general. |
| NFR | `scripts/gate.sh backend full` (Ruff `ANN`, mypy strict, `lint-imports` con `app.domain` sin I/O, cobertura ≥ 85 %). |

## Tasks

### Wave 1
- [ ] T1 @backend-expert: Crear `backend/app/domain/tick_size.py` (tipos, `parse_tick_size_config`, `to_config_decimal`, `extract_ticker`, `resolve_table`, `lookup_tick`) y `backend/tests/test_tick_size_domain.py` — _outcome: los tests de dominio pasan para límites ±1 tick en ambos lados, rangos abiertos, tablas de un rango, validación de config y elección Panel líder/general (AC-10, AC-11, AC-12, AC-15, AC-16, AC-17, AC-18, AC-20)_
- [ ] T2 @backend-expert: Agregar `MarketDataSymbolNotFoundError`, `BasePriceUnavailableError` y `TickSizeNotDefinedError` a `backend/app/domain/errors.py` con tests en `backend/tests/test_errors.py` — _outcome: las tres clases son `DomainError` con `status`/`title` y se traducen a problem+json (AC-5, AC-6, AC-18)_
- [ ] T3 @backend-expert: Crear `backend/config/tick_sizes.toml` con las cuatro tablas completas del Anexo BYMA N° 3569 (08-09-2025), `asignacion`, `panel_lider` y los comentarios de fuente, escala de renta fija y edición — _outcome: el archivo existe, es TOML válido (`python -c "import tomllib; tomllib.load(open(...,'rb'))"`) y cada rango coincide con el PDF (AC-13, AC-15)_
- [ ] T4 @backend-expert: Agregar `DEFAULT_TICK_SIZES_FILE` y `tick_sizes_file` a `backend/app/core/config.py`, `TICK_SIZES_FILE` a `.env.example`, y tests en `backend/tests/test_config.py` — _outcome: `Settings().tick_sizes_file` apunta por defecto a `backend/config/tick_sizes.toml` y se sobreescribe con `TICK_SIZES_FILE` (AC-14)_
- [ ] T5: Copiar `config/` en los targets `dev`, `builder` y `prod` de `backend/Dockerfile` y montar `./backend/config:/app/config:ro` en `docker-compose.dev.yml` — _outcome: `docker build --target prod backend` produce una imagen con `/app/config/tick_sizes.toml` (AC-14)_

### Wave 2 (depends on T1, T2, T3, T4)
- [ ] T6 @backend-expert: Implementar `LatestMarketDataSource`, `get_base_price`, `TickSizeConfigLoadError`, `load_tick_size_config`, `get_tick_size_config` y `get_tick_size` en `backend/app/services/utils_instrument.py`, con tests en `backend/tests/test_utils_instrument_service.py` — _outcome: los tests con dobles de prueba pasan para prioridad LA/OP/CL, valores inválidos, símbolo ausente, errores de red, orden de llamadas, tipos sin tabla y propagación de errores (AC-1, AC-2, AC-3, AC-4, AC-5, AC-6, AC-7, AC-8, AC-9, AC-18, AC-19)_
- [ ] T7 @backend-expert: Crear `backend/tests/test_tick_size_config_file.py` que carga el TOML versionado real y lo verifica contra la tabla esperada del Anexo, más archivo faltante/inválido y cambio de valor tras limpiar caché — _outcome: el gate del backend falla si el archivo no carga, si un `InstrumentType` no está decidido o si un tick no coincide con el Anexo (AC-13, AC-14, AC-16, AC-17, AC-20)_

### Wave 3 (depends on T6)
- [ ] T8 @backend-expert: Cargar `get_tick_size_config()` en el `lifespan` de `backend/app/main.py` con log `tick_sizes_loaded`, test de arranque con `TICK_SIZES_FILE` inválido, y una línea en `backend/CLAUDE.md` sobre dónde se actualiza la tabla — _outcome: con un TOML inválido el backend no arranca y el error nombra el archivo y la tabla; `scripts/gate.sh changed full` sale con 0 (AC-16, AC-20)_

## Open Questions

- [ ] **Composición del Panel líder.** La lista de `panel_lider.simbolos` del plan es la composición conocida del S&P Merval; hay que confirmarla contra la publicación vigente de BYMA antes de mergear.
- [ ] **Formato del símbolo para Panel líder.** Se asumió que Matriz usa `"MERV - XMEV - <TICKER> - <plazo>"` y que la lista guarda tickers sin plazo (`extract_ticker`). Si las acciones llegan con otro formato, ajustar `extract_ticker` o listar símbolos completos.
- [ ] **`market_id` de la market data.** `get_base_price` filtra solo por `symbol` y no pasa `market_id` a `get_latest` por defecto, porque no está confirmado que `market-data-client` use la misma convención que Matriz (`"ROFX"`). Revisar con datos reales.
- [ ] **Fila «sin datos» de `get_latest`.** Se decidió tratar una fila con `market_data=None` (y `note`) como «sin precio base» (AC-5) y no como «símbolo inexistente» (AC-6). Revisar si conviene lo contrario.

## Critical Decisions

### Critical Decision — T6: La fila «sin datos» no trae `market_data=None`
- **What**: `get_base_price` no chequea `market_data is None`; la fila «sin datos» (con `note`) se resuelve como `BasePriceUnavailableError` porque sus `LA`/`OP`/`CL` vienen vacíos. El test la arma con `MarketDataSnapshot.from_api({"symbol": ..., "note": ...})`.
- **Why**: en `market-data-client` v0.7.1, `MarketDataSnapshot.market_data` es el Null Object `MarketDataEntries` (nunca `None`), así que el chequeo sería código muerto y mypy strict lo marcaría como inalcanzable. El comportamiento (AC-5) es el que pidió el plan.
- **Affects**: `backend/app/services/utils_instrument.py`, `backend/tests/test_utils_instrument_service.py`; la Open Question sobre la fila «sin datos» sigue igual.
