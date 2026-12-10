# Tipo de instrumento, precio base, tick size, bandas y mejor precio

El backend clasifica un instrumento de Matriz en un `InstrumentType` a partir de su código CFI (ISO 10962), decide si su precio se divide por 100, obtiene su precio base y su tick size, valida un precio contra las bandas de BYMA y calcula el mejor precio posible para comprar o vender. Todavía no lo usa ningún endpoint ni pantalla: es una utilidad interna para los servicios que conviertan precios.

## Dónde vive cada pieza

| Pieza | Archivo | Capa |
|---|---|---|
| `InstrumentType`, `CFI_TO_INSTRUMENT_TYPE`, `classify_cficode`, `should_divide_price_by_100` | `backend/app/domain/utils_instrument.py` | Dominio puro, sin I/O ni `matriz_client` |
| `Side`, `TickTable`, `TickSizeConfig`, `parse_tick_size_config`, `resolve_table`, `lookup_tick`, `extract_ticker` | `backend/app/domain/tick_size.py` | Dominio puro, sin I/O |
| `InstrumentDetailSource`, `InstrumentTypeCache`, `get_instrument_type` | `backend/app/services/utils_instrument.py` | Servicio, consulta `matriz-client` |
| `PriceBandsConfig`, `parse_price_bands_config`, `band_limits`, `is_price_within_band` | `backend/app/domain/price_bands.py` | Dominio puro, sin I/O |
| `is_valid_price`, `best_level_price`, `shift_by_tick` | `backend/app/domain/best_price.py` | Dominio puro, sin I/O |
| `LatestMarketDataSource`, `get_base_price`, `load_tick_size_config`, `get_tick_size_config`, `get_tick_size` | `backend/app/services/utils_instrument.py` | Servicio, consulta `market-data-client` y lee el TOML |
| `load_price_bands_config`, `get_price_bands_config`, `is_within_price_bands`, `get_best_possible_price` | `backend/app/services/utils_instrument.py` | Servicio, consulta ambas fuentes y lee el TOML |
| Tablas de ticks | `backend/config/tick_sizes.toml` (ruta en `TICK_SIZES_FILE`) | Configuración versionada |
| Bandas de precio | `backend/config/price_bands.toml` (ruta en `PRICE_BANDS_FILE`) | Configuración versionada |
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
4. Sumar el tipo a `[asignacion]` de `backend/config/tick_sizes.toml`, con una tabla o `"sin_tabla"`, y a `[asignacion]` de `backend/config/price_bands.toml`, con una banda o `"sin_banda"`: si falta en cualquiera de los dos, el backend no arranca.
5. Actualizar los tests de `backend/tests/test_utils_instrument_domain.py`, `backend/tests/test_tick_size_config_file.py` y `backend/tests/test_price_bands_config_file.py`.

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

tick = get_tick_size("MERV - XMEV - GGAL - 48hs", InstrumentType.ACCION, "BUY", Decimal("100"))
```

Es sincrónica y sin I/O: no resuelve el tipo ni consulta market data. Quien llama pasa el tipo (por ejemplo, de `get_instrument_type`) y el precio sobre el que se busca el rango. `tick_sizes=None` usa la tabla cargada al arrancar.

- **`side` es dirección, no punta del libro:** `BUY` indica que el precio sube desde `price` y `SELL`, que baja. Solo cambia el resultado cuando `price` es exactamente un límite: `SELL` devuelve el tick del rango que termina en el límite y `BUY`, el del rango siguiente. Por ejemplo, en Panel líder con precio 100, `SELL` → `0.10` (próximo precio 99,90) y `BUY` → `0.25` (100,25).
- **Tabla por tipo:** `BONO` y `OBLIGACION_NEGOCIABLE` usan Renta Fija, `LETRA` usa Letras y `CEDEAR` usa Panel líder. Una `ACCION` usa Panel líder si su ticker (`extract_ticker`: `"MERV - XMEV - GGAL - 48hs"` → `"GGAL"`) está en `[panel_lider].simbolos`, y Panel general si no.
- **Sin tabla:** `FUTURO`, `OPCION_SOBRE_ACCION` y `OPCION_SOBRE_FUTURO` lanzan `TickSizeNotDefinedError` (`422`).
- **Renta fija:** los rangos del Anexo están expresados sobre el precio cada 100 nominales, que es la escala de la market data. No se aplica `should_divide_price_by_100`: un `BONO` a 75 devuelve `0.01`.

## Bandas de precio

```python
from app.services.utils_instrument import is_within_price_bands

ok = await is_within_price_bands(matriz_client, market_data_client, "AL30", Decimal("97"))
```

Devuelve `True` si `price` cae en `[base × (1 − pct/100), base × (1 + pct/100)]`, límites incluidos, con el precio base de `get_base_price` y el porcentaje asignado al tipo en `price_bands.toml`.

- **Valores del Anexo:** 5 % para `ACCION` y `CEDEAR` (base 1.000 acepta 1.050 y rechaza 1.050,01) y 3 % para `BONO`, `OBLIGACION_NEGOCIABLE` y `LETRA` (base 100 acepta 97 y rechaza 96,99).
- **Sin banda:** `FUTURO`, `OPCION_SOBRE_ACCION` y `OPCION_SOBRE_FUTURO` devuelven siempre `True`, sin consultar market data.
- **Precio inválido:** cero, negativo, NaN o infinito devuelve `False` sin consultar ninguna fuente.
- **Escala:** el precio base se usa tal cual, sin `should_divide_price_by_100` ni redondeo al tick. Los límites se calculan en `Decimal`.
- Los errores de `get_instrument_type` y `get_base_price` se propagan sin tocar: nunca se responde `True` ni `False` con un dato faltante.

## Mejor precio posible

```python
from app.services.utils_instrument import get_best_possible_price

price = await get_best_possible_price(matriz_client, market_data_client, "AL30", "BUY")  # Decimal | None
```

Devuelve el precio que mejora en un tick la mejor punta del lado de la orden: `BUY` → mejor bid (el más alto) + tick; `SELL` → mejor ask (el más bajo) − tick. El tick se busca con el precio de referencia que realmente se usa, no con el precio base.

- **Una sola consulta:** hace una única llamada a `get_latest` y toma el libro y el precio base del mismo snapshot.
- **Niveles inválidos:** un nivel con precio `None`, NaN, infinito, cero o negativo cuenta como ausente.
- **Libro vacío:** si el lado pedido no tiene niveles válidos, usa el precio base (`LA` → `OP` → `CL`) con el mismo tick.
- **`None`:** si la market data no tiene el símbolo, si no hay precio base o si en `SELL` el resultado queda en cero o menos. Nunca se inventa un precio.
- **Errores:** `TickSizeNotDefinedError` se lanza antes de consultar market data; `MarketDataUnavailableError` y los errores de `get_instrument_type` se propagan.
- **Fuera de alcance:** no verifica que el resultado quede dentro de las bandas ni que no cruce la punta contraria, y no redondea al tick una referencia que no sea múltiplo del tick.

## Actualizar la tabla de ticks

Los valores salen del Anexo de la Circular BYMA N° 3569 (versión 08-09-2025, `byma-docs/BYMA-CIR3569-Anexo_tick_size.pdf`) y viven en `backend/config/tick_sizes.toml`, no en el código.

1. Editar el TOML. Cada rango declara su límite superior incluido (`hasta`). El inferior es el `hasta` del rango anterior y no se incluye. El último rango no lleva `hasta`. Los números van entre comillas: `"0.10"`.
2. Actualizar `version` y la tabla esperada de `backend/tests/test_tick_size_config_file.py`.
3. Reiniciar el backend: la tabla se carga una vez por proceso. En Docker de desarrollo, el archivo está montado y no hace falta un rebuild.

Al arrancar, el backend valida el archivo y registra `tick_sizes_loaded`. Si el archivo falta o es inválido, el backend no arranca y el error nombra el archivo y la tabla o el rango. Se consideran inválidos un tick no positivo, límites que no son estrictamente crecientes, un rango abierto que no es el último, un valor que no es decimal, un tipo de `InstrumentType` sin decidir o un símbolo del Panel líder vacío o duplicado. Para usar otro archivo, definí `TICK_SIZES_FILE` en el `.env` de la raíz.

## Actualizar las bandas de precio

Los porcentajes salen de la sección «Bandas de Precio» del mismo Anexo y viven en `backend/config/price_bands.toml`.

1. Editar `[bandas]` (porcentajes entre comillas, mayores que 0 y menores que 100: `"5.00"`) o `[asignacion]` (cada `InstrumentType` a una banda o a `"sin_banda"`).
2. Actualizar `version` y la tabla esperada de `backend/tests/test_price_bands_config_file.py`.
3. Reiniciar el backend.

Al arrancar, el backend valida el archivo y registra `price_bands_loaded`. Si falta o es inválido (porcentaje no decimal o fuera de rango, tipo desconocido o sin asignar, banda inexistente), no arranca y el error nombra el archivo y la clave. Para usar otro archivo, definí `PRICE_BANDS_FILE` en el `.env` de la raíz.

**Pendiente:** la composición del Panel líder y el formato del símbolo de Matriz todavía no se confirmaron contra datos reales de BYMA.
