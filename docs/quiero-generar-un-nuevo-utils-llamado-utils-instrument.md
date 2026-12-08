# Tipo de instrumento, precio base y tick size

El backend clasifica un instrumento de Matriz en un `InstrumentType` a partir de su código CFI (ISO 10962), decide si su precio se divide por 100, obtiene su precio base y su tick size. Todavía no lo usa ningún endpoint ni pantalla: es una utilidad interna para los servicios que conviertan precios.

## Dónde vive cada pieza

| Pieza | Archivo | Capa |
|---|---|---|
| `InstrumentType`, `CFI_TO_INSTRUMENT_TYPE`, `classify_cficode`, `should_divide_price_by_100` | `backend/app/domain/utils_instrument.py` | Dominio puro, sin I/O ni `matriz_client` |
| `Side`, `TickTable`, `TickSizeConfig`, `parse_tick_size_config`, `resolve_table`, `lookup_tick`, `extract_ticker` | `backend/app/domain/tick_size.py` | Dominio puro, sin I/O |
| `InstrumentDetailSource`, `InstrumentTypeCache`, `get_instrument_type` | `backend/app/services/utils_instrument.py` | Servicio, consulta `matriz-client` |
| `LatestMarketDataSource`, `get_base_price`, `load_tick_size_config`, `get_tick_size_config`, `get_tick_size` | `backend/app/services/utils_instrument.py` | Servicio, consulta `market-data-client` y lee el TOML |
| Tablas de ticks | `backend/config/tick_sizes.toml` (ruta en `TICK_SIZES_FILE`) | Configuración versionada |
| `InstrumentNotFoundError`, `UnclassifiedInstrumentError`, `MarketDataSymbolNotFoundError`, `BasePriceUnavailableError`, `TickSizeNotDefinedError` | `backend/app/domain/errors.py` | Errores de dominio (`DomainError`) |

## Tabla CFI

La comparación es por igualdad exacta del código completo.

| `cficode` | `InstrumentType` | ¿Dividir precio por 100? |
|---|---|---|
| `ESXXXX` | `ACCION` | No |
| `EMXXXX` | `CEDEAR` | No |
| `DBXXXX` | `BONO` | Sí |
| `DBXXFR` | `OBLIGACION_NEGOCIABLE` | Sí |
| `DYXTXR` | `LETRA` | Sí |
| `FXXXSX` | `FUTURO` | No |
| `OCASPS`, `OPASPS` | `OPCION_SOBRE_ACCION` | No |
| `OCAFXS`, `OPAFXS` | `OPCION_SOBRE_FUTURO` | No |

`should_divide_price_by_100` solo responde `True` o `False`: dividir el precio es trabajo de quien la llama.

## Uso

```python
from app.domain.utils_instrument import should_divide_price_by_100
from app.services.utils_instrument import get_instrument_type

instrument_type = await get_instrument_type(matriz_client, "AL30")  # market_id="ROFX"
if should_divide_price_by_100(instrument_type):
    ...
```

`source` es cualquier objeto con `get_instrument_detail(symbol, market_id)` (el `AsyncClient` de `matriz-client` o un doble en los tests). Quien llama crea y cierra el cliente.

## Comportamiento

- **Caché:** el tipo resuelto se guarda en memoria por `(market_id, symbol)` durante 10 minutos (`CACHE_TTL`), medidos con el `Clock` inyectable. Los errores no se cachean. El caché por defecto es global por proceso; los tests pasan su propio `InstrumentTypeCache`.
- **Instrumento no encontrado:** si el `instrumentId` del detalle no coincide exactamente con el símbolo y el mercado pedidos (incluido un detalle vacío), lanza `InstrumentNotFoundError` (`404`).
- **CFI sin clasificar:** si `cficode` es `None` o no está en la tabla, registra el log `warning` `instrument_type_unclassified` con `symbol`, `market_id` y `cficode`, y lanza `UnclassifiedInstrumentError` (`422`). No existe un tipo «desconocido»: nunca se opera con una clasificación incierta.
- **Errores de Matriz:** `PrimaryAPIError`, `AuthenticationError`, `MatrizDecodeError` o `httpx.HTTPError` se propagan sin tocar. Un símbolo que Primary rechaza con `status: "ERROR"` llega como `PrimaryAPIError`, no como `InstrumentNotFoundError`.

## Agregar un tipo nuevo

1. Sumar el miembro a `InstrumentType` (los nombres son estables: renombrar uno es un cambio incompatible).
2. Sumar el código a `CFI_TO_INSTRUMENT_TYPE`.
3. Sumar la rama en `should_divide_price_by_100`: si falta, mypy falla por el `assert_never`.
4. Sumar el tipo a `[asignacion]` de `backend/config/tick_sizes.toml`, con una tabla o `"sin_tabla"`: si falta, el backend no arranca.
5. Actualizar los tests de `backend/tests/test_utils_instrument_domain.py` y `backend/tests/test_tick_size_config_file.py`.

## Precio base

```python
from app.services.utils_instrument import get_base_price

price = await get_base_price(market_data_client, "AL30")  # Decimal
```

`source` es cualquier objeto con `get_latest(symbol=..., market_id=...)` (el `AsyncClient` de `market-data-client` o un doble en los tests).

- **Prioridad:** último operado (`LA.price`), si no hay, apertura (`OP`), y si tampoco, cierre del día anterior (`CL.price`). Un valor `None`, NaN, infinito, cero o negativo cuenta como ausente.
- **Conversión:** `Decimal` vía `str`, nunca `Decimal(float)`. El precio no se divide por 100.
- **Errores:** si no hay fila para el símbolo, lanza `MarketDataSymbolNotFoundError` (`404`). Si no hay ningún precio válido, incluida la fila «sin datos», lanza `BasePriceUnavailableError` (`422`). Si `market-data-client` o la red fallan, registra el log `base_price_fetch_failed` sin el mensaje y lanza `MarketDataUnavailableError` (`502`).

## Tick size

```python
from app.services.utils_instrument import get_tick_size

tick = await get_tick_size(matriz_client, market_data_client, "MERV - XMEV - GGAL - 48hs", "BUY")
```

Resuelve el tipo con `get_instrument_type`, elige la tabla y, solo si el tipo tiene tabla, consulta el precio base y busca el tick.

- **`side` es dirección, no punta del libro:** `BUY` indica que el precio sube desde el base y `SELL`, que baja. Solo cambia el resultado cuando el precio base es exactamente un límite: `SELL` devuelve el tick del rango que termina en el límite y `BUY`, el del rango siguiente. Por ejemplo, en Panel líder con base 100, `SELL` → `0.10` (próximo precio 99,90) y `BUY` → `0.25` (100,25).
- **Tabla por tipo:** `BONO` y `OBLIGACION_NEGOCIABLE` usan Renta Fija, `LETRA` usa Letras y `CEDEAR` usa Panel líder. Una `ACCION` usa Panel líder si su ticker (`extract_ticker`: `"MERV - XMEV - GGAL - 48hs"` → `"GGAL"`) está en `[panel_lider].simbolos`, y Panel general si no.
- **Sin tabla:** `FUTURO`, `OPCION_SOBRE_ACCION` y `OPCION_SOBRE_FUTURO` lanzan `TickSizeNotDefinedError` (`422`) sin consultar la market data.
- **Renta fija:** los rangos del Anexo están expresados sobre el precio cada 100 nominales, que es la escala de la market data. No se aplica `should_divide_price_by_100`: un `BONO` a 75 devuelve `0.01`.
- Los errores de `get_instrument_type` y `get_base_price` se propagan sin tocar.

## Actualizar la tabla de ticks

Los valores salen del Anexo de la Circular BYMA N° 3569 (versión 08-09-2025, `byma-docs/BYMA-CIR3569-Anexo_tick_size.pdf`) y viven en `backend/config/tick_sizes.toml`, no en el código.

1. Editar el TOML. Cada rango declara su límite superior incluido (`hasta`). El inferior es el `hasta` del rango anterior y no se incluye. El último rango no lleva `hasta`. Los números van entre comillas: `"0.10"`.
2. Actualizar `version` y la tabla esperada de `backend/tests/test_tick_size_config_file.py`.
3. Reiniciar el backend: la tabla se carga una vez por proceso. En Docker de desarrollo, el archivo está montado y no hace falta un rebuild.

Al arrancar, el backend valida el archivo y registra `tick_sizes_loaded`. Si el archivo falta o es inválido, el backend no arranca y el error nombra el archivo y la tabla o el rango. Se consideran inválidos un tick no positivo, límites que no son estrictamente crecientes, un rango abierto que no es el último, un valor que no es decimal, un tipo de `InstrumentType` sin decidir o un símbolo del Panel líder vacío o duplicado. Para usar otro archivo, definí `TICK_SIZES_FILE` en el `.env` de la raíz.

**Pendiente:** la composición del Panel líder y el formato del símbolo de Matriz todavía no se confirmaron contra datos reales de BYMA.
