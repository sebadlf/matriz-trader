# Requirements: utils_instrument — bandas de precio y mejor precio posible

## Introduction

Se agregan dos funciones al servicio `utils_instrument` del backend (`app/services/utils_instrument.py`, con la lógica pura en `app/domain/`):

- `is_within_price_bands(symbol, price)`: indica si `price` está dentro de la banda de precio que BYMA permite para el instrumento, tomando como referencia el precio de `get_base_price(symbol)`.
- `get_best_possible_price(symbol, side)`: devuelve el precio que mejora en un tick la mejor punta del libro del lado de la orden. Para `BUY` parte del mejor bid (`BI`) y le suma el tick. Para `SELL` parte del mejor ask (`OF`) y le resta el tick. Si esa punta está vacía, usa `get_base_price(symbol)` como referencia. Si tampoco hay precio base, devuelve `None`.

**Dependencia.** `get_base_price`, `get_tick_size`, el archivo `backend/config/tick_sizes.toml` y `byma-docs/BYMA-CIR3569-Anexo_tick_size.pdf` existen en la rama `feat/en-utils-instrument`, que todavía no está mergeada en `main`. Esta feature parte de esa rama o espera a que se mergee.

Valores de la sección «Bandas de Precio» del Anexo de la Circular BYMA N° 3569 (versión 08-09-2025):

| Concepto del Anexo | Banda |
|---|---|
| Renta Variable | 5,00 % |
| Renta Fija | 3,00 % |
| Límite Ejecución Orden a Mercado | 5,00 % (fuera de alcance) |

Asignación propuesta de `InstrumentType` a banda, igual criterio que en las tablas de ticks: `ACCION` y `CEDEAR` → Renta Variable; `BONO`, `OBLIGACION_NEGOCIABLE` y `LETRA` → Renta Fija; `FUTURO`, `OPCION_SOBRE_ACCION` y `OPCION_SOBRE_FUTURO` → sin banda en el Anexo (ver Open Questions).

La banda se interpreta como el intervalo cerrado `[base × (1 − pct/100), base × (1 + pct/100)]`. Por ejemplo, una acción con precio base 1.000 acepta precios de 950 a 1.050, ambos inclusive.

Los porcentajes no se escriben en el código. Se guardan en un archivo de configuración versionado, como los ticks, para poder actualizarlos sin tocar la lógica.

## User Stories

- US-1: As a desarrollador del backend, I want saber si un precio está dentro de la banda de precio BYMA del instrumento respecto de su precio base, so that pueda rechazar antes del envío una orden que el mercado va a rechazar.
- US-2: As a operador de estrategias, I want que los porcentajes de las bandas salgan de un archivo de configuración versionado, por tipo de instrumento, so that pueda actualizarlos cuando BYMA cambie el Anexo sin modificar código.
- US-3: As a trader manual, I want obtener el mejor precio posible para comprar o vender, un tick mejor que la mejor punta del libro de mi lado, so that mi orden quede primera en el libro sin calcular el tick a mano.
- US-4: As a trader manual, I want que el mejor precio posible use el precio base cuando el libro de mi lado está vacío y que devuelva `None` cuando no hay ningún precio, so that nunca se arme una orden con un precio inventado.

## Acceptance Criteria (EARS notation)

- AC-1: WHEN `is_within_price_bands` se llama con un símbolo y un precio THEN the system SHALL obtener el precio base con `get_base_price(symbol)`, el tipo con `get_instrument_type` y el porcentaje de banda asignado a ese tipo en el archivo de configuración. (US-1, US-2)
- AC-2: WHEN el precio está entre `base × (1 − pct/100)` y `base × (1 + pct/100)`, límites incluidos THEN the system SHALL devolver `True`. (US-1)
- AC-3: WHEN el precio es menor que el límite inferior o mayor que el límite superior de la banda THEN the system SHALL devolver `False`. (US-1)
- AC-4: WHEN se cargan los valores del Anexo BYMA N° 3569 (versión 08-09-2025) THEN the system SHALL aplicar 5 % a `ACCION` y `CEDEAR` y 3 % a `BONO`, `OBLIGACION_NEGOCIABLE` y `LETRA` (por ejemplo: `ACCION` con base 1.000 acepta 1.050 y rechaza 1.050,01; `BONO` con base 100 acepta 97 y rechaza 96,99). (US-1, US-2)
- AC-5: WHEN `is_within_price_bands` compara el precio con la banda THEN the system SHALL usar el precio base tal como lo entrega `get_base_price`, sin aplicar `should_divide_price_by_100`, y calcular los límites en `Decimal` sin pasar por `float`. (US-1)
- AC-6: IF `price` es cero, negativo, NaN o infinito THEN the system SHALL devolver `False` sin consultar market data. (US-1)
- AC-7: IF `get_base_price` o `get_instrument_type` lanzan un error THEN the system SHALL propagarlo desde `is_within_price_bands` sin devolver `True` ni `False`. (US-1)
- AC-8: IF el tipo de instrumento figura como sin banda en el archivo de configuración THEN the system SHALL lanzar una subclase de `DomainError` que nombre el símbolo y el tipo, sin devolver `True` ni `False`. (US-1, US-2)
- AC-9: WHEN se cambia un porcentaje del archivo de configuración y se reinicia el backend THEN the system SHALL usar el valor nuevo sin cambios en el código Python. (US-2)
- AC-10: IF el archivo de bandas falta, no se puede parsear, tiene un porcentaje que no es un decimal mayor que 0 y menor que 100, o le falta algún miembro de `InstrumentType` (asignado a una banda o marcado explícitamente como sin banda) THEN the system SHALL fallar al cargarlo con un error que nombre el archivo y la clave inválida, en lugar de arrancar con una configuración parcial. (US-2)
- AC-11: WHEN el gate del backend corre THEN the system SHALL verificar que el archivo de bandas versionado carga sin errores y contiene los porcentajes del Anexo de AC-4. (US-2)
- AC-12: WHEN `get_best_possible_price` se llama con `side` `BUY` y el libro tiene al menos un bid con precio válido THEN the system SHALL devolver el precio del mejor bid (el más alto) más el tick size del instrumento para `BUY`. (US-3)
- AC-13: WHEN `get_best_possible_price` se llama con `side` `SELL` y el libro tiene al menos un ask con precio válido THEN the system SHALL devolver el precio del mejor ask (el más bajo) menos el tick size del instrumento para `SELL`. (US-3)
- AC-14: WHEN `get_best_possible_price` evalúa una punta del libro THEN the system SHALL tratar como ausente un nivel con precio `None`, NaN, infinito, cero o negativo. (US-3, US-4)
- AC-15: IF la punta del lado pedido no tiene ningún nivel válido THEN the system SHALL usar `get_base_price(symbol)` como precio de referencia y aplicarle el tick del mismo modo que en AC-12 y AC-13. (US-4)
- AC-16: IF la punta del lado pedido no tiene niveles válidos y `get_base_price` lanza `BasePriceUnavailableError` o `MarketDataSymbolNotFoundError` THEN the system SHALL devolver `None`. (US-4)
- AC-17: IF la consulta de market data falla por red o por un error de `market-data-client` (`MarketDataUnavailableError`) THEN the system SHALL propagar el error tipado sin devolver un precio ni `None`. (US-4)
- AC-18: IF el tipo del instrumento no tiene tabla de ticks (`TickSizeNotDefinedError`) o no se puede clasificar THEN the system SHALL propagar el error desde `get_best_possible_price` sin devolver un precio. (US-4)
- AC-19: IF el precio resultante de restar el tick en `SELL` es cero o negativo THEN the system SHALL devolver `None`. (US-4)
- AC-20: WHEN `get_best_possible_price` devuelve un precio THEN the system SHALL devolverlo como `Decimal` exacto, múltiplo del tick aplicado respecto del precio de referencia, sin pasar por `float`. (US-3)

## Out of Scope

- «Límite Ejecución Orden a Mercado» (5 %), subastas, precio de cierre y el resto del Anexo que no son «Bandas de Precio».
- Bandas para futuros y opciones (mercado ROFX/A3): no están en el Anexo BYMA.
- Validar que el resultado de `get_best_possible_price` quede dentro de las bandas, o que no cruce la punta contraria del libro (ver Open Questions).
- Redondear al tick un precio de referencia que no sea múltiplo del tick.
- Exponer las funciones en la API HTTP (`openapi.json`, cliente Orval) o en el frontend.
- Recargar el archivo de configuración en caliente sin reiniciar el backend.
- Persistir las bandas en PostgreSQL.

## Non-Functional Requirements

- Precios, porcentajes, límites de banda y ticks son `Decimal` de punta a punta. Los precios de la market data se convierten con `Decimal(str(x))`, nunca `Decimal(float)` (`backend/CLAUDE.md`).
- El cálculo de la banda y del mejor precio a partir de valores ya obtenidos es puro y sin I/O, y vive en `app.domain` sin importar `fastapi`, `sqlalchemy`, `httpx`, `matriz_client` ni `market_data_client` — lo verifica `uv run lint-imports`.
- El archivo de bandas es TOML, se lee con `tomllib` (`parse_float=Decimal`), está versionado en `backend/config/` junto a `tick_sizes.toml`, cita en un comentario la circular y la versión de la que salen los valores, y se edita sin conocer Python. No se agregan dependencias nuevas.
- Si se agrega una variable de entorno para la ruta del archivo, va en `.env.example` con un valor de ejemplo y un comentario.
- Las funciones nuevas tienen anotaciones de tipo y pasan `mypy --strict` y Ruff con `ANN` — lo verifica `scripts/gate.sh backend full`.
- Los tests no hacen llamadas de red: `market-data-client` y `matriz-client` se reemplazan por dobles de prueba.
- Cada criterio AC-1 a AC-20 tiene al menos un test en `backend/tests/`. Los límites de la banda se prueban justo en el límite, apenas adentro y apenas afuera. La cobertura del backend se mantiene en el 85 % o más.

## Open Questions

- [x] **Tipo de retorno.** El pedido dice `Optional[float]`, pero las reglas del repo (`CLAUDE.md`, `backend/CLAUDE.md`) exigen `Decimal` para precios. Propuesta: `get_best_possible_price(...) -> Decimal | None` y `price: Decimal` en `is_within_price_bands` (AC-20). ¿Lo confirmás, o necesitás `float` por algún consumidor externo? — **Resolved:** Confirmado: `get_best_possible_price(symbol, side) -> Decimal | None` y `is_within_price_bands(symbol, price: Decimal) -> bool`. Hoy no hay ningún consumidor externo que necesite `float`, porque las funciones no se exponen por HTTP ni al frontend (Out of Scope). Además, `backend/CLAUDE.md` exige `Decimal` para todo precio. Si más adelante alguien necesita otro formato, la conversión se hace en el borde. En la API sería `string`, como el resto de los precios, y nunca `float` dentro del dominio. Las firmas no aceptan `float`: mypy `strict` se encarga de que quien llame convierta antes, con `Decimal(str(x))`.
- [x] **Con qué precio se calcula el tick.** Hoy `get_tick_size(symbol, side)` elige el rango con el precio base (`LA` → `OP` → `CL`), no con el bid o el ask. Si el bid es 99,90 y el base 101, el tick de Panel líder sería 0,25 en lugar de 0,10. Propuesta: calcular el tick con el precio de referencia que realmente se usa (mejor bid o ask, o el base en el fallback), reutilizando la búsqueda de la tabla de ticks. ¿O preferís llamar a `get_tick_size(symbol, side)` tal cual? — **Resolved:** Modificar get_tick_size(instrument_type, side, price) para que la funcion best_possible_price pueda, luego de obtener estos datos y pasarlos como parametros
- [x] **Instrumentos sin banda.** Propuesta: `FUTURO` y las opciones lanzan un `DomainError` (AC-8), igual que con los ticks. ¿O preferís que `is_within_price_bands` devuelva `True`, es decir, sin restricción? — **Resolved:** Estos instruments types siempre decuelven is_within_price_bands == True ya que no se usan bandas para estoy instrumentos
- [x] **Cruce del libro.** Si el spread es de un solo tick (bid 100, ask 100,25 con tick 0,25), comprar a bid + tick da 100,25, el mismo precio que el ask, y la orden se ejecuta como taker. Propuesta: no se corrige en esta feature (Out of Scope). ¿O querés que en ese caso se devuelva el mismo bid (o `None`) para no cruzar? — **Resolved:** Es correcto que la orden se ejecute cuando hay un solo tick de diferencia. Devolver el valor tal como esta planteado

## Resolved Decisions
<!-- Generated from Open Questions — settled answers that inform the plan. -->
- ****Tipo de retorno.** El pedido dice `Optional[float]`, pero las reglas del repo (`CLAUDE.md`, `backend/CLAUDE.md`) exigen `Decimal` para precios. Propuesta: `get_best_possible_price(...) -> Decimal | None` y `price: Decimal` en `is_within_price_bands` (AC-20). ¿Lo confirmás, o necesitás `float` por algún consumidor externo?** — Confirmado: `get_best_possible_price(symbol, side) -> Decimal | None` y `is_within_price_bands(symbol, price: Decimal) -> bool`. Hoy no hay ningún consumidor externo que necesite `float`, porque las funciones no se exponen por HTTP ni al frontend (Out of Scope). Además, `backend/CLAUDE.md` exige `Decimal` para todo precio. Si más adelante alguien necesita otro formato, la conversión se hace en el borde. En la API sería `string`, como el resto de los precios, y nunca `float` dentro del dominio. Las firmas no aceptan `float`: mypy `strict` se encarga de que quien llame convierta antes, con `Decimal(str(x))`.
- ****Con qué precio se calcula el tick.** Hoy `get_tick_size(symbol, side)` elige el rango con el precio base (`LA` → `OP` → `CL`), no con el bid o el ask. Si el bid es 99,90 y el base 101, el tick de Panel líder sería 0,25 en lugar de 0,10. Propuesta: calcular el tick con el precio de referencia que realmente se usa (mejor bid o ask, o el base en el fallback), reutilizando la búsqueda de la tabla de ticks. ¿O preferís llamar a `get_tick_size(symbol, side)` tal cual?** — Modificar get_tick_size(instrument_type, side, price) para que la funcion best_possible_price pueda, luego de obtener estos datos y pasarlos como parametros
- ****Instrumentos sin banda.** Propuesta: `FUTURO` y las opciones lanzan un `DomainError` (AC-8), igual que con los ticks. ¿O preferís que `is_within_price_bands` devuelva `True`, es decir, sin restricción?** — Estos instruments types siempre decuelven is_within_price_bands == True ya que no se usan bandas para estoy instrumentos
- ****Cruce del libro.** Si el spread es de un solo tick (bid 100, ask 100,25 con tick 0,25), comprar a bid + tick da 100,25, el mismo precio que el ask, y la orden se ejecuta como taker. Propuesta: no se corrige en esta feature (Out of Scope). ¿O querés que en ese caso se devuelva el mismo bid (o `None`) para no cruzar?** — Es correcto que la orden se ejecute cuando hay un solo tick de diferencia. Devolver el valor tal como esta planteado
