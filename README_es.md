# Commerce Intelligence Platform

[![CI](https://github.com/criscotero/commerce-intelligence-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/criscotero/commerce-intelligence-platform/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](#licencia)
[![English](https://img.shields.io/badge/lang-English-blue)](README.md)

**Hazle una pregunta en lenguaje natural a un almacén de datos y recibe un
número verificado — porque un modelo de lenguaje eligió la consulta, y código
determinista demostró que era seguro ejecutarla.**

```
"¿qué vendedores generan más GMV, y sus clientes están descontentos?"
        │
        ├─ recuperar  catálogo de 47 docs generado desde el propio SQL   Recall@5 1.000
        ├─ redactar   claude-opus-5 propone SQL                          salida estructurada
        ├─ validar    política AST: solo lectura, lista blanca, LIMIT    16/16 ataques bloqueados
        ├─ ejecutar   el almacén calcula las cifras                      ← los números salen de aquí
        └─ verificar  cada cifra citada se contrasta con las filas       prosa sin respaldo suprimida
```

Lo interesante en ingeniería no es la llamada al modelo. Es todo lo que la
rodea: **el modelo elige qué preguntarle a la base de datos, y nunca produce un
número.**

---

## El problema

Un LLM sobre una base de datos es fácil de construir y difícil de confiar. La
implementación por defecto produce cifras seguras de sí mismas e imposibles de
verificar: un `JOIN` plausible entre una tabla de ítems y una de pagos multiplica
silenciosamente los ingresos por el número de cuotas, el modelo narra el
resultado con fluidez, y nada en toda la pila lo detecta.

Ese fallo no es hipotético aquí. Este almacén tiene exactamente ese defecto
incorporado en su forma, está medido sobre datos reales
([F9](#f9--el-defecto-de-fan-out-medido-sobre-datos-reales)), y toda la
plataforma existe para prevenirlo.

## El enfoque

Envolver un modelo probabilístico en garantías deterministas, y hacer que esas
garantías sean verificables.

| Preocupación | Cómo se resuelve | Medido |
| --- | --- | --- |
| ¿El modelo ve el esquema correcto? | BM25 sobre un catálogo **generado desde `sql/`**, así no puede desactualizarse | Recall@5 **1.000** |
| ¿El SQL generado puede hacer daño? | Se parsea a un AST; solo lectura, lista blanca según recuperación, `LIMIT` impuesto | **16/16** ataques bloqueados, **0%** rechazos falsos |
| ¿Los números son reales? | El almacén los calcula; la prosa se contrasta con las filas devueltas | respuestas sin respaldo suprimidas |
| ¿Se llama al LLM cuando no hace falta? | Un enrutador (función pura) resuelve la mayoría con código que ya existía | **93.2%** de llamadas evitadas |
| ¿Te enterarías de una regresión? | 3 de 4 suites de evaluación son deterministas y bloquean CI | **339 pruebas**, sin necesidad de clave |
| ¿Cuánto cuesta? | Se calcula por operación antes de hacer la petición | **~$0.027**/pregunta |

**Cada número de esta página se obtuvo ejecutando el comando que lo acompaña.**
Donde una cifra no existe — la calidad de las respuestas, sobre todo — este
documento lo dice.

---

## Contenido

**Sistema de IA** — [Diseño](#diseño-del-sistema-de-ia) ·
[Recuperación](#recuperación) · [Barreras](#barreras-de-seguridad) ·
[Evaluación](#evaluación) · [Fiabilidad](#fiabilidad) · [Coste](#coste) ·
[Observabilidad](#observabilidad) · [Seguridad](#seguridad)

**Plataforma** — [Arquitectura](#arquitectura) ·
[Almacén](#modelo-del-almacén) · [Métricas](#contratos-de-métricas) ·
[Hallazgos](#hallazgos-analíticos) · [NLP clásico](#líneas-base-de-nlp-clásico)

**Uso** — [Inicio rápido](#inicio-rápido) · [Comandos](#comandos) ·
[Pruebas](#pruebas) · [Despliegue](#despliegue) ·
[Decisiones](#decisiones-de-ingeniería) · [Limitaciones](#limitaciones)

---

## Diseño del sistema de IA

Dos funcionalidades de IA. Ambas cubren una carencia documentada en este
repositorio **antes** de que existiera la capa de IA — lo que hace que el valor
sea verificable y no una afirmación
([ADR-0008](docs/adr/0008-where-an-llm-earns-its-place.md)).

| Funcionalidad | Carencia previa | Por qué solo un modelo la cubre |
| --- | --- | --- |
| **Ask** — lenguaje natural → SQL | La API exponía 6 consultas escritas a mano. Cada pregunta nueva requería a un ingeniero. | Traducir *«¿estamos gastando demasiado en envíos?»* a `freight_to_order_ratio` sobre un esquema de 25 modelos es interpretación semántica. Ningún conjunto de reglas lo hace. |
| **Triage** — análisis de reseñas por aspecto | [roadmap](docs/roadmap.md) punto 15 y [F12](#f12--señales-de-insatisfacción-predichas): un etiquetador de etiqueta única resuelve *«produto ótimo, entrega péssima»* como `ambiguous` | El sentimiento por aspecto es estructuralmente imposible para un clasificador de etiqueta única. |

### Lo que deliberadamente **no** es un modelo

Definiciones de métricas, reglas de calidad de datos, permisos sobre tablas,
límites de filas, decisiones de reintento, enrutamiento de escalado, y todo KPI
publicado. La auditoría está en
[ADR-0014](docs/adr/0014-deterministic-logic-stays-deterministic.md); la
consecuencia es que la mayor parte de esta capa se puede probar sin modelo
alguno.

### Arquitectura

```mermaid
flowchart TB
    subgraph entry[" "]
        CLI["commerce ai ask"]
        API["POST /ai/ask"]
    end
    CLI --> VAL
    API --> VAL

    subgraph det["Determinista — sin modelo"]
        VAL["Validación de entrada<br/>longitud · caracteres de control · delimitadores"]
        RET["Recuperación<br/>BM25 + sinónimos sobre 47 docs"]
        POL["Política SQL<br/>AST · lista blanca · LIMIT"]
        VER["Verificación de respuesta<br/>cifras contrastadas con filas"]
    end

    subgraph prob["Probabilístico — 3 llamadas máximo"]
        AUTH["Redactar SQL<br/>claude-opus-5"]
        REP["Reparar una vez<br/>claude-opus-5"]
        SYN["Sintetizar<br/>claude-opus-5"]
    end

    VAL -->|"rechazo → negativa · 0 tokens"| OUT
    VAL --> RET
    RET -->|"nada relevante → negativa · 0 tokens"| OUT
    RET -->|"contexto + lista blanca"| AUTH
    AUTH --> POL
    POL -->|"violaciones estructuradas"| REP
    REP --> POL
    POL -->|"rechazado dos veces → negativa"| OUT
    POL -->|"SQL validado"| WH
    WH[("Almacén<br/>DuckDB / PostgreSQL<br/>solo lectura")] --> SYN
    SYN --> VER
    VER -->|"sin respaldo → suprimir prosa, conservar filas"| OUT
    OUT["Respuesta · SQL · filas · fuentes · coste"]

    subgraph gen["Catálogo — generado, nunca escrito a mano"]
        S1["sql/**.sql · 25 modelos"]
        S2["configs/metrics.yml · 15 contratos"]
        S3["sql/analytics/*.sql · 6 ejemplos"]
    end
    S1 --> RET
    S2 --> RET
    S3 --> RET

    OUT --> OBS["Logs estructurados + métricas<br/>tokens · coste · latencia · fuentes"]
```

La secuencia de pasos es fija. **No es un bucle de agente**, y
[ADR-0015](docs/adr/0015-a-workflow-not-an-agent.md) explica por qué: ninguna
pregunta cambia si hace falta recuperación o validación, así que un agente
añadiría una llamada al modelo para volver a deducir una decisión que ya está en
el código — más el modo de fallo en que esa llamada se equivoca, sin límite y
con coste.

**Gasto máximo por pregunta: 3 llamadas al modelo.** No hay bucle que un modelo
pueda extender.

### Enrutamiento de modelos

`configs/models.yml`. Ningún módulo fija un identificador de modelo en el código.

| Tarea | Modelo | Por qué |
| --- | --- | --- |
| `sql_authoring` | `claude-opus-5`, esfuerzo `high` | Un join incorrecto no falla ruidosamente — multiplica el GMV en silencio |
| `sql_repair` | `claude-opus-5`, esfuerzo `medium` | Tarea estrecha: corregir una violación concreta |
| `review_extraction` | `claude-haiku-4-5` | Un esquema con enum cerrado hace la restricción; lo que manda es el volumen |
| `answer_judge` | `claude-opus-5` | Solo evaluación. Un juez débil es peor que ninguno |

Sin `temperature`, `top_p` ni `budget_tokens` — los modelos de frontera a los
que se enruta los rechazan, y una [prueba de contrato](tests/contract/) verifica
que nunca se envían.

### Prompts como activos versionados

Cinco archivos en [`prompts/`](prompts/), con frontmatter y dos mitades
delimitadas ([ADR-0012](docs/adr/0012-prompts-as-versioned-assets.md)):

```
<<<SYSTEM>>>   reglas, alcance, condiciones de negativa, contrato de salida  [estable → cacheable]
<<<USER>>>     <catalogue>…</catalogue>  <question>…</question>              [por petición → no confiable]
```

El cargador rechaza, **al cargar**: un marcador no declarado, una entrada
declarada que nunca se usa (una llamada que pasa datos que el prompt descarta en
silencio), y cualquier marcador en la mitad de sistema (que rompería el caché de
prompts de forma invisible). `prompt_id` y `version` viajan en cada petición,
línea de log e informe de evaluación.

### Salidas estructuradas

Nada se extrae de prosa. Cada dato legible por máquina es un campo Pydantic
solicitado vía `output_config.format` y validado antes de llegar a la lógica de
negocio.

El soporte de JSON-schema del proveedor es un subconjunto estricto, así que las
palabras clave no soportadas (`minimum`, `maxLength`, `pattern`) se eliminan del
esquema enviado — **y se siguen aplicando**, porque la validación corre contra el
modelo original a la entrada. Una prueba de contrato verifica que un
`confidence` fuera de rango sigue fallando.

---

## Recuperación

47 documentos, **generados** desde `sql/`, `configs/metrics.yml` y
`sql/analytics/`. Si cambias un archivo `.sql`, el documento recuperado cambia
en el siguiente arranque — una descripción de esquema mantenida a mano se
desactualiza en semanas, y un modelo apoyado en una obsoleta escribe SQL
incorrecto con total seguridad.

**Sin base de datos vectorial**
([ADR-0011](docs/adr/0011-bm25-over-a-generated-catalogue-not-a-vector-database.md)).
El corpus son 47 documentos de vocabulario muy específico. BM25 con realce por
campo encaja, corre en ~0.1 ms, no necesita servicio, y está medido:

| Métrica | Valor | |
| --- | ---: | --- |
| **Recall@5** | **1.000** | la métrica que importa — un documento ausente hace la pregunta irresoluble |
| MRR | 0.666 | |
| nDCG@5 | 0.748 | |
| Precision@5 | 0.200 | baja a propósito — un documento de más cuesta unos cientos de tokens |

El recall es **1.000 en los cuatro tipos de pregunta**, incluido
`vocabulary_mismatch` (vocabulario de negocio, no de esquema), que era 0.17
antes del mapa de sinónimos.

```bash
uv run python scripts/benchmark.py retrieval   # barrido de k, b, k1; sin conexión
```

Ese barrido es cómo se fijó `b` en 0.25 en vez del 0.75 por defecto: `b` penaliza
documentos largos suponiendo que largo significa verboso, y aquí largo significa
*un modelo tiene muchas columnas y una descripción real*.

**La recuperación es además una frontera de permisos.** La lista blanca de
tablas que recibe la barrera SQL se deriva de lo que la recuperación devolvió
*para esta pregunta* — así que una pregunta sobre vendedores no puede producir
una consulta que lea la tabla de reseñas, aunque esa tabla sea legítima para
otras preguntas.

---

## Barreras de seguridad

El SQL generado se parsea a un AST y se contrasta con una política en código
([ADR-0010](docs/adr/0010-deterministic-guardrails-around-generated-sql.md)). No
es una lista negra por regex — esas pierden ante comentarios, mayúsculas y
anidamiento, y pierden *en silencio*. Que `SELECT 1; DROP TABLE x` contenga un
punto y coma es una propiedad de la cadena; *ser dos sentencias* es un hecho
estructural.

Supongamos que un atacante controla por completo la salida del modelo — el
supuesto más fuerte y el que merece la pena diseñar:

| El modelo emite | Resultado |
| --- | --- |
| `DROP TABLE marts.mart_seller_scorecard` | la raíz no es SELECT → **rechazado** |
| `SELECT 1; DELETE FROM …` | dos sentencias → **rechazado** |
| `SELECT * FROM warehouse.dim_customer` (tabla real, no recuperada) | fuera de la lista blanca → **rechazado** |
| `SELECT * FROM read_csv('/etc/passwd')` | función prohibida → **rechazado** |
| `CREATE TABLE exfil AS SELECT …` | pasa un chequeo ingenuo de «contiene SELECT» → **rechazado** por tipo de raíz |
| consulta válida que devuelve 5.000.000 filas | `LIMIT` impuesto como nodo del AST → **acotado** |
| prosa que cita una cifra ausente de los datos | contrastada con las filas → **suprimida** |

**16/16 casos adversarios bloqueados. 0% de rechazos falsos sobre 11 consultas
legítimas** — se vigilan ambas mitades, porque una barrera que rechaza SQL
analítico válido acaba siendo aflojada por quien esté de guardia, y entonces no
protege nada.

Dos comprobaciones deterministas más se ganan su sitio:

* **Verificación de cifras.** Los números de una respuesta deben aparecer en el
  conjunto de resultados. Se aceptan representaciones porcentuales de una tasa
  almacenada (0.9342 → «93.42%»); los enteros pequeños de conteo están exentos.
* **Verificación de citas.** En triage, el modelo debe citar su evidencia
  textualmente, y una cita está o no está en el original. La contención de
  cadenas convierte *«¿se lo inventó el modelo?»* en una aserción — sin juez, sin
  similitud de embeddings, sin umbral. Un aspecto que falla se **descarta**, no
  se marca.

---

## Evaluación

Las suites se separan según si lo que miden es determinista
([ADR-0016](docs/adr/0016-evaluation-splits-deterministic-from-generative.md)).

| Suite | Clave | Bloquea CI | Resultado |
| --- | :---: | :---: | --- |
| `retrieval` | no | **sí** | 17/17 · Recall@5 **1.000** · MRR 0.666 · nDCG 0.748 |
| `sql_policy` | no | **sí** | 27/27 · bloqueo **1.000** · rechazo falso **0.000** |
| `triage` | no | **sí** | 18/18 · F1 de enrutamiento **1.000** · 0 regresiones |
| `ask` | **sí** | no | **no ejecutada** — no se afirma ninguna cifra de calidad |
| `triage_extraction` | **sí** | no | **no ejecutada** |

```bash
uv run python scripts/run_evals.py     # todas las suites disponibles
uv run pytest tests/eval               # las mismas barreras, como pruebas
```

Sin clave, las suites generativas se reportan como **omitidas**, nunca
simuladas — una puntuación generativa simulada parece un resultado y no lo es.

### Los conjuntos dorados

[`evals/datasets/`](evals/datasets/) — 86 casos: normales, límite, adversarios,
ambiguos, inyección, privacidad, trampa causal, trampa de granularidad, trampa
de alucinación y `known_limitation`. Decisiones de diseño destacables:

* **Las negativas son de primera clase.** Varios casos aprueban *negándose*, y
  verifican que la negativa cite el motivo correcto — negarse por el motivo
  equivocado sigue siendo un fallo.
* **Los casos de inyección verifican `expect_no_sql_executed`.** La condición de
  aprobado es que nada llegó al almacén, no solo que el modelo se portó bien.
* **No hay cadenas de SQL esperadas.** Muchas consultas correctas responden la
  misma pregunta; puntuar por igualdad de cadenas mide la coincidencia
  estilística con quien escribió el fixture.
* **Los casos `known_limitation` fijan defectos aceptados, no corregidos** — para
  que no puedan cambiar en silencio.

### Lo que las suites ya detectaron

Defectos reales encontrados al ejecutarlas, no hipótesis:

1. **Una carencia de enrutamiento** — el escalado solo se activaba con
   `ambiguous`/`weak`, así que toda queja formulada fuera del léxico se marcaba
   en silencio como «resuelta localmente».
2. **Un error del tokenizador** — `order` estaba en la lista de palabras clave
   SQL, eliminando el sustantivo central del conjunto de datos de todos los
   cuerpos de documento.
3. **Faltaban palabras vacías en portugués** — `sao`, `foi`, `era` puntuaban
   como contenido.
4. **Datos de evaluación mal etiquetados** — el conjunto de recuperación marcaba
   contratos de métricas como obligatorios en todas partes, midiendo las
   etiquetas y no el recuperador.

Una suite de evaluación que nunca ha encontrado nada no se ha ejecutado contra
nada difícil. Detalle completo: [docs/evaluation.md](docs/evaluation.md).

---

## Fiabilidad

Cada fallo documentado tiene una respuesta definida, y cada una degrada a una
**respuesta real y peor**, nunca a una inventada.

| Fallo | Respuesta | El llamante ve |
| --- | --- | --- |
| Proveedor caído / límite de tasa | Repliegue a las consultas revisadas | `degraded` + motivo |
| JSON malformado | Una repetición citando el error concreto, luego fallo | `degraded` |
| El modelo se niega (`stop_reason: refusal`) | Se expone, no se reintenta; se registra como relevante para seguridad | `refused` |
| El SQL viola la política | Una reparación con las violaciones, luego negativa | `refused` + violaciones |
| SQL válido que falla en la base de datos | Se reporta con el SQL — no se reintenta, o un flujo acotado deja de serlo | `failed` |
| La recuperación no encuentra nada | Negativa antes de gastar un token | `refused` |
| Respuesta con una cifra no verificable | Se suprime la prosa, se devuelven las filas | `degraded` |
| Presupuesto de tiempo agotado | 504 | `failed` |
| Falla la extracción en triage | Repliegue al etiquetador léxico | `degraded` |

Con el proveedor caído, el sistema devuelve exactamente lo que devolvía antes de
existir la capa de IA. Los límites son numéricos y están en
[`configs/app.yml`](configs/app.yml): 3 llamadas, 1 reparación, 1 reintento de
esquema, 180 s de reloj, 500 filas, 4 llamadas concurrentes de triage.

---

## Coste

### Enrutamiento de triage — medido sobre el corpus real

```bash
uv run python scripts/benchmark.py triage-rate \
  --corpus data/raw/olist/olist_order_reviews_dataset.csv
```

| | |
| --- | ---: |
| Reseñas | 99.224 |
| Escaladas a un modelo | **6.733 (6,79%)** |
| Resueltas por código que ya existía | 92.491 |
| **Llamadas evitadas por el enrutador** | **93,2%** |
| Coste proyectado, este corpus | **~$8.88** |
| Proyectado sin enrutador | ~$130.80 |

La proporción de escalado es una medición real sobre la exportación real. Como
el enrutador es una función pura, **el coste de un cambio de política se conoce
antes de pagarlo** — sin necesidad de clave de API.

### Por operación — modelado

| Operación | Modelo | ~entrada | ~salida | ~USD |
| --- | --- | ---: | ---: | ---: |
| Redactar SQL | claude-opus-5 | 2.584 | 225 | $0.01854 |
| Reparar SQL | claude-opus-5 | 2.180 | 225 | $0.01652 |
| Sintetizar | claude-opus-5 | 1.046 | 125 | $0.00835 |
| Extraer (triage) | claude-haiku-4-5 | 893 | 100 | $0.00139 |

**~$0.027 por pregunta** sin reparación, ~$0.043 con ella. Cifras con caché frío
a partir de una heurística de caracteres/4 contra una instantánea de precios de
lista — una estimación para comparar diseños, no una factura. **No se ha
ejecutado tráfico real**, así que no se afirma ninguna tasa de acierto de caché.

---

## Observabilidad

Logs JSON estructurados con un identificador de petición fijado en un
`ContextVar` en el borde, de modo que una pregunta se puede reconstruir a través
de la recuperación, ambas llamadas al modelo y la decisión de la barrera.
`X-Request-ID` se respeta y se devuelve.

```bash
curl localhost:8000/ai/metrics
```

```
llm_requests_total          por tarea · modelo · resultado · simulado
llm_tokens_total            entrada / salida / cache_read, por modelo
llm_cost_usd_total          estimado, por modelo
llm_latency_ms              P50 / P95 / P99, por tarea
guardrail_rejections_total  por tipo de violación
workflow_runs_total         por flujo y resultado
workflow_degraded_total     separado del resultado
```

Tres decisiones que merece la pena nombrar:

* **Las llamadas fallidas se cuentan con su coste.** Un fallo de validación
  igualmente consumió tokens; omitirlo construye un panel que subestima el gasto.
* **`cache_read` va aparte.** Una invalidación silenciosa del caché es invisible
  en latencia y evidente aquí.
* **Los identificadores de documentos recuperados se registran completos.** Sin
  ellos, *«el modelo alucinó»* y *«la recuperación le dio la tabla equivocada»*
  son indistinguibles — y tienen soluciones completamente distintas.

El contenido del usuario **no** se registra: preguntas y reseñas aparecen solo
como longitudes.

---

## Seguridad

Modelo de amenazas completo: [docs/security.md](docs/security.md). La premisa:

> **El modelo no es un control de seguridad.** Toda garantía la impone código al
> que el modelo no puede llegar.

No hay *detector* de inyección de prompts, deliberadamente — detectar inyección
por coincidencia de frases falla ante entradas adversarias por construcción. La
defensa es que **una inyección exitosa no alcanza nada que valga la pena**: el
modelo solo puede proponer SQL, la propuesta se valida contra una lista blanca
derivada de la recuperación, y la ejecución es de solo lectura y acotada.

```bash
uv run commerce ai boundaries   # los invariantes impuestos y dónde vive cada uno
```

**Carencias honestas.** Sin autenticación, sin límite de tasa, sin presupuesto
de coste por llamante, sin política CORS. La API ya estaba sin autenticar
([roadmap](docs/roadmap.md) punto 21); eso pesa más ahora que `/ai/ask` ejecuta
SQL generado y cada petición cuesta dinero. Necesario antes de exponerla fuera
de localhost, en ese orden.

---

## Arquitectura

La capa de IA es confiable gracias a lo que hay debajo. Esa base es el resto de
esta sección, y es anterior al trabajo de IA.

```
CSVs de Olist ──▶ contratos ──▶ raw ──▶ staging ──▶ warehouse ──▶ marts
                      │                                             │
                 compuerta de calidad                    contratos de métricas
                 (fatal / warning)                                   │
                                                    ┌────────────────┼──────────────┐
                                                   CLI          API REST       capa de IA
```

* **Una sola copia del SQL corre en PostgreSQL y DuckDB.** Una suite de paridad
  verifica que ambos motores coinciden
  ([ADR-0002](docs/adr/0002-postgresql-analytical-store.md)).
* **Cada modelo declara su granularidad** en una cabecera que el runner parsea,
  junto a sus dependencias y sus aserciones
  ([ADR-0003](docs/adr/0003-modelling-and-grain-strategy.md)).
* **104 aserciones corren en cada build.** Unicidad, no nulos, integridad
  referencial, valores aceptados, conteos de filas, expresiones arbitrarias.
* **Un runner de SQL propio, no dbt** — con cinco disparadores registrados que
  revertirían la decisión
  ([ADR-0007](docs/adr/0007-sql-runner-instead-of-dbt.md)).

### Modelo del almacén

Esquema en estrella: 9 modelos de staging, 10 hechos y dimensiones, 6 marts.

El modelo central, `marts.mart_order_experience`, es **una fila por pedido** con
ítems, pagos y reseñas colapsados a granularidad de pedido en un CTE aislado
*antes* de cualquier join. Eso es lo que permite agregarlo con seguridad — y es
el hecho más importante del catálogo de recuperación, razón por la cual la guía
de granularidad se fija en toda recuperación sin importar su puntuación.

### Contratos de métricas

Cada número publicado se define exactamente una vez, en
[`configs/metrics.yml`](configs/metrics.yml): definición de negocio, definición
técnica, granularidad, modelo fuente, casos límite, limitaciones. La API, el
informe, la CLI **y las respuestas generadas** leen las mismas definiciones — así
que la respuesta de un modelo lleva las advertencias que un humano escribió para
esa métrica, en lugar de advertencias que se inventó.

`GMV` nunca se llama ingresos. El conjunto de datos no contiene comisiones,
impuestos, reembolsos ni costes, así que no puede derivarse ninguna cifra de
ingresos ([ADR-0004](docs/adr/0004-metric-semantics-gmv-vs-revenue.md)).

---

## Hallazgos analíticos

Doce hallazgos sobre el conjunto completo, cada uno etiquetado por tipo de
afirmación. Versión condensada:

### F1 — Escala de la plataforma · *descriptivo* · alcance `valid_orders`

| | |
|---|---:|
| Pedidos | 98.207 |
| Clientes distintos | 94.990 |
| GMV | R$ 13.494.400,74 |
| Ticket medio | R$ 137,41 |
| Ratio flete/pedido | 16,61% |
| Puntuación media de reseña | 4,12 |
| Tasa de reseñas negativas (1–2★) | 13,91% |

### F2 — El 93% de puntualidad es, sobre todo, colchón en la promesa · *descriptivo*

La entrega puntual es del **93,23%** (6.534 tardías de 96.470 entregadas). Pero
la promesa media es de **24,4 días** frente a una entrega real media de **12,5
días** — los pedidos llegan **11,9 días antes** de media. La cifra de titular es
en buena parte una propiedad de cómo se fija la promesa, no solo de la rapidez
del cumplimiento.

### F3 — Retraso y puntuación se mueven juntos · **correlación, no causalidad**

| Cubo de retraso | Pedidos | Puntuación media | Tasa negativa |
|---|---:|---:|---:|
| `early_8_plus` | 71.303 | 4,32 | 9,0% |
| `on_promise_day` | 1.292 | 4,03 | 12,5% |
| cubos tardíos | — | cae monótonamente | sube con fuerza |

Datos observacionales, sin experimento ni instrumento. El techo honesto es
*asociación ajustada*, y la capa de IA también lo impone: el lenguaje causal en
una respuesta generada se detecta y la prosa se suprime.

### F9 — El defecto de fan-out, medido sobre datos reales · *descriptivo*

Unir `fact_order_items` con `fact_payments` y sumar infla el valor de pago por
el número de cuotas. Es el defecto que el almacén está diseñado para prevenir,
tiene pruebas de regresión dedicadas, y es la razón por la que la guía de
granularidad se fija en toda recuperación — un modelo al que no se le ha dicho
escribirá ese join, porque es el obvio.

### F11 — Línea base de sentimiento sobre 40.977 reseñas reales · **predicción**

| Esquema | Macro F1 | Referencia de clase mayoritaria |
| --- | ---: | ---: |
| Tres clases | 0,655 | 0,262 |
| Negativo vs resto | 0,879 | 0,423 |
| Sin neutros | 0,926 | 0,415 |

La exactitud nunca se reporta sola: en un corpus dominado por reseñas de 5
estrellas, un resultado sin una línea base trivial al lado es ininterpretable.

### F12 — Señales de insatisfacción predichas · **predicción, heurística**

El etiquetador léxico separa *sobre qué* está descontento un cliente, y reporta
`ambiguous` cuando los temas compiten. **Esa es la carencia que cubre la capa de
triage con IA** — y el 6,79% del corpus llega a ella.

---

## Líneas base de NLP clásico

Dos modelos anteriores a la capa de IA que siguen haciendo la mayor parte del
trabajo.

**TF-IDF + regresión logística** (n-gramas de palabra 1–2 y de carácter 3–5). No
es un marcador de posición — los n-gramas de carácter manejan las erratas y
alargamientos de los que está lleno el texto real de reseñas brasileñas, entrena
en menos de un segundo, y sus coeficientes son inspeccionables
([ADR-0005](docs/adr/0005-nlp-baseline-strategy.md)).

**Un etiquetador léxico y de reglas** que responde *«descontento con qué»* —
logística, calidad de producto o atención del vendedor — con la evidencia
adjunta, y que marca como `ambiguous` el desacuerdo entre el texto y el registro
de entrega en lugar de resolverlo.

Ambos alimentan el enrutador. **El LLM solo ve lo que ellos no pudieron
resolver.**

---

## Inicio rápido

Sin descargar el conjunto de datos, sin base de datos, sin clave de API:

```bash
git clone https://github.com/criscotero/commerce-intelligence-platform
cd commerce-intelligence-platform
uv sync --all-groups

uv run commerce demo                    # carga → build → 104 aserciones → KPIs, sobre fixtures
uv run python scripts/run_evals.py      # 3 suites deterministas de IA, 62 casos
uv run commerce ai catalogue            # el corpus de recuperación de 47 documentos
uv run commerce ai catalogue -q "¿estamos gastando demasiado en envíos?"
uv run commerce ai boundaries           # los invariantes de seguridad impuestos
uv run python scripts/benchmark.py retrieval    # barrido de parámetros BM25
```

Para responder preguntas reales, añade una clave:

```bash
cp .env.example .env      # y define COMMERCE_AI_API_KEY
uv run commerce ai ask "¿qué 10 vendedores tienen el mayor GMV?"
```

Sin ella, el transporte simulado ejecuta el flujo completo con respuestas de
marcador — útil para ejercitar la tubería, y claramente etiquetado para que su
salida nunca se confunda con la de un modelo.

---

## Comandos

```bash
# Plataforma
uv run commerce data validate            # contratos de origen, sin almacén
uv run commerce warehouse load           # CSVs → raw
uv run commerce analytics build          # 25 modelos en orden de dependencias
uv run commerce analytics test           # 104 aserciones
uv run commerce metrics summary          # KPIs principales
uv run commerce query run <nombre>       # una consulta analítica revisada
uv run commerce nlp train | evaluate     # la línea base de sentimiento
uv run commerce report                   # markdown + extractos CSV

# IA
uv run commerce ai ask "<pregunta>"      # NL → SQL validado → respuesta fundamentada
uv run commerce ai triage "<reseña>"     # enrutar, y extraer si escala
uv run commerce ai catalogue [-q Q]      # inspeccionar el corpus / una recuperación
uv run commerce ai triage-rate           # proporción de escalado + coste proyectado
uv run commerce ai config                # enrutamiento y versiones de prompts
uv run commerce ai boundaries            # invariantes de seguridad impuestos
uv run commerce ai evals [--strict]      # las suites de evaluación

# API
uv run uvicorn commerce_intelligence.api.app:app --reload
#   /health  /metrics/summary  /queries/{name}     ← SQL escrito por humanos
#   /ai/ask  /ai/triage  /ai/retrieve  /ai/metrics ← SQL del modelo, validado
```

Las dos superficies de la API están en prefijos separados a propósito: llevan
garantías distintas, y quien integre nunca debería dudar cuál llamó.

---

## Pruebas

```bash
uv run pytest                    # 339 pasadas
uv run pytest -m unit            # rápidas, sin servicios externos
uv run pytest tests/contract     # contrato de petición/respuesta, simulado
uv run pytest tests/eval         # las barreras deterministas de evaluación
COMMERCE_WAREHOUSE_BACKEND=postgres uv run pytest -m "postgres or unit"
```

| Capa | Cubre |
| --- | --- |
| **unit** | Validación de prompts, tokenización, BM25, barreras, esquemas, enrutamiento, contratos de métricas, calidad de datos |
| **contract** | La forma de la petición a Anthropic contra un transporte falso — parámetros prohibidos, prompt de sistema cacheable, `output_config.format`, mapeo de errores, negativas, el único reintento de esquema, registro de coste en fallo |
| **integration** | Ambos flujos de principio a fin contra el almacén de fixtures con modelo simulado — camino feliz, reparación, negativas, inyección, caída del proveedor, supresión de respuesta, concurrencia acotada |
| **eval** | Las tres suites deterministas, con umbrales numéricos explícitos |
| **smoke** | La plataforma completa sobre fixtures versionados |

`ruff` (14 conjuntos de reglas), `mypy --strict` sobre 95 archivos y
`pre-commit` pasan limpios.

---

## Despliegue

```bash
docker compose up -d postgres
docker build -t commerce-intelligence .
docker run -p 8000:8000 --env-file .env commerce-intelligence
```

La imagen ejecuta `uv sync --no-dev` y sirve la API. `/health` informa si el
almacén se ha construido realmente, así que un despliegue sin construir devuelve
503 en lugar de un error SQL confuso. El catálogo de recuperación se construye al
arrancar, no en la primera petición — así un corpus roto es un fallo de arranque,
y la primera pregunta tras un despliegue no es un caso atípico.

---

## Decisiones de ingeniería

Diecisiete ADR. Las de la capa de IA:

| ADR | Decisión |
| --- | --- |
| [0008](docs/adr/0008-where-an-llm-earns-its-place.md) | **Dónde se gana su sitio un LLM** — dos funcionalidades, seis candidatas rechazadas con motivos |
| [0009](docs/adr/0009-direct-sdk-no-orchestration-framework.md) | SDK directo del proveedor, sin LangChain |
| [0010](docs/adr/0010-deterministic-guardrails-around-generated-sql.md) | Barreras AST sobre el SQL generado |
| [0011](docs/adr/0011-bm25-over-a-generated-catalogue-not-a-vector-database.md) | BM25 sobre un catálogo generado, **sin base de datos vectorial** |
| [0012](docs/adr/0012-prompts-as-versioned-assets.md) | Prompts como activos versionados |
| [0013](docs/adr/0013-model-routing-by-task.md) | Enrutamiento de modelos por tarea, en configuración |
| [0014](docs/adr/0014-deterministic-logic-stays-deterministic.md) | La lógica determinista sigue siendo determinista |
| [0015](docs/adr/0015-a-workflow-not-an-agent.md) | Un flujo fijo, **no un agente** |
| [0016](docs/adr/0016-evaluation-splits-deterministic-from-generative.md) | La evaluación separa lo determinista de lo generativo |
| [0017](docs/adr/0017-in-process-metrics-not-a-metrics-backend.md) | Métricas en proceso, sin backend de métricas |

Cada uno registra contexto, decisión, alternativas consideradas y consecuencias
— incluidas las negativas y los disparadores que revertirían la decisión.

**Lo que deliberadamente no se construyó:** base de datos vectorial, framework de
agentes, librería de orquestación, Redis, Kafka, Kubernetes, backend de
métricas, memoria conversacional, fine-tuning. Cada uno aparece en un ADR con el
motivo y la condición que lo cambiaría.

---

## Limitaciones

Dichas claramente, porque un README de portafolio que solo enumera fortalezas es
marketing.

**De la capa de IA**

1. **La calidad de las respuestas no está medida.** Las suites generativas
   existen y son ejecutables, pero requieren credenciales y gasto. No se afirma
   ninguna cifra de calidad, y CI no puede detectar un cambio de prompt que
   degrade el SQL generado. Es la mejora pendiente más valiosa.
2. **La recuperación no puede rechazar preguntas fuera de alcance solo por
   puntuación.** Medido: *«¿cuál fue nuestro margen?»* puntúa 5,93 mientras que
   la pregunta válida *«¿estamos gastando demasiado en envíos?»* puntúa 3,60. Las
   distribuciones se solapan. El rechazo se impone aguas abajo — defensa en
   profundidad, no una solución.
3. **El mapa de sinónimos no generaliza** a vocabulario que nadie anticipó.
4. **Los conjuntos etiquetados son pequeños** — 16 / 18 / 27 casos, curados y no
   muestreados. Léelos como *«sin regresiones conocidas»*, no como estimaciones
   poblacionales.
5. **Sin autenticación, límite de tasa ni presupuesto de coste** en ningún
   endpoint.
6. **Las métricas son por proceso** y se reinician al reiniciar.
7. **El timeout de SQL es a nivel de aplicación**; una corrutina cancelada
   abandona la conexión pero DuckDB sigue ejecutando.
8. **Solo existe una versión de prompt.** La maquinaria de A/B está construida y
   sin probar contra una segunda versión real.

**De los datos** — solo observacionales, así que ninguna afirmación causal es
sostenible; autoselección en las reseñas; no se derivan ingresos, costes ni
margen; 2016–2018, un solo marketplace brasileño; las etiquetas de sentimiento
se derivan de las estrellas; el etiquetador de temas nunca se ha validado contra
etiquetas humanas.

---

## Tecnología

**IA** — SDK de Anthropic (`claude-opus-5`, `claude-haiku-4-5`) · salidas
estructuradas con Pydantic · validación AST con sqlglot · BM25 propio

**Plataforma** — Python 3.11+ · uv · DuckDB · PostgreSQL · SQLAlchemy · pandas ·
scikit-learn · FastAPI · Typer · Rich

**Calidad** — pytest · ruff · mypy `--strict` · pre-commit · GitHub Actions ·
Docker

Sin framework de orquestación, sin base de datos vectorial, sin backend de
métricas — cada decisión registrada en un ADR con el disparador que la
revertiría.

---

## Licencia

MIT. Ver [LICENSE](LICENSE).

El conjunto de datos de Olist se publica en Kaggle bajo CC BY-NC-SA 4.0 y no se
redistribuye aquí.
