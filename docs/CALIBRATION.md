# Calibración con material real

Los umbrales de la aplicación (cuándo dos conceptos parecen el mismo, cuándo dos fuentes merecen un enlace, qué cuenta como «la misma afirmación») y las estimaciones de coste se fijaron con material de prueba (archivos PRUEBA). Con tu material pueden quedarse cortos o pasarse. Esta guía dice cómo comprobarlo.

**Lo que ya hace la aplicación sola:** IA → **Calibración** (o `kos calibrate` en el servidor) mide cada umbral con tus decisiones en Revisión y compara el coste real de cada trabajo de IA con lo que se estimó antes de lanzarlo. Es un informe: no cambia nada.

## 1. Material para la prueba

Elige un lote pequeño pero representativo (≈ 1-2 € de IA):

| Qué | Cuántos | Por qué |
|---|---|---|
| Artículos científicos en PDF (uno escaneado) | 5 | DOI, referencias, OCR, estudios |
| Un libro o manual largo (> 150 págs.) | 1 | capítulos, memoria del worker |
| Apuntes o presentaciones de un curso (con notas del ponente) | 1 curso | importar curso, PowerPoint |
| Una clase grabada (audio o vídeo, 30-60 min) | 1 | transcripción, quién habla |
| Dos fuentes que traten **lo mismo** con otras palabras | 2 | duplicados por significado, enlaces |
| Exportación de Zotero o `My Clippings.txt` | 1 | importaciones, subrayados |

Ponles una rama y un nombre reconocible para poder borrarlas después si quieres.

## 2. Pasos

1. **Sube** el lote (el curso con «Importar un curso desde su carpeta»). Comprueba en Sistema que no queda nada en «error».
2. **Extrae el conocimiento** de cada fuente (página de la fuente → «Extraer conceptos»). Apunta la estimación que muestra antes de empezar: ahora queda guardada en el trabajo y la calibración la compara con el coste real.
3. **Busca duplicados** (Conceptos → «Buscar duplicados») y **analiza** las fuentes (enlaces propuestos).
4. **Decide en Revisión** todo lo que salga: acepta o rechaza con criterio, sin «descartar» por pereza (lo descartado no cuenta). Hacen falta unas **20 decisiones por tipo** para que el informe sugiera algo.
5. Abre **IA → Calibración**:
   - «justo encima del umbral rechazas la mayoría» → el umbral es bajo; súbelo al valor sugerido.
   - «aceptas casi todo, incluso en el umbral» → se puede bajar un paso para encontrar más. Lo que queda por debajo nunca se te propuso, así que no se puede medir: bájalo poco a poco y vuelve a mirar.
   - «la estimación se queda corta / es muy prudente» → la fórmula de esa tarea necesita otro factor (la tabla da los tokens medios reales de entrada y salida).
6. Pásame el informe (`kos calibrate --json` en el VPS) y ajusto las constantes; están en el código (la columna «dónde» del informe dice el archivo) para que cada cambio quede revisado y con sus pruebas.

## 3. Umbrales sin rastro de decisiones (a mano)

Estos no generan propuestas que aceptes o rechaces, así que el informe no puede medirlos. Comprobación rápida:

- **Búsqueda por significado** (`KOS_SEMANTIC_MIN_SCORE`, 0,80): haz 10 búsquedas típicas en Buscar con modo «significado». En la respuesta de `/api/search?q=…&mode=semantic` cada resultado trae `semantic_score`: apunta la puntuación del **último resultado útil** y la del **primero que no tiene nada que ver**. El umbral debe quedar entre las dos; si aparecen resultados sin relación, súbelo (se cambia en el `.env`, sin tocar el código).
- **Pasajes parecidos** («Ver también», 0,88): en un fragmento, `/api/segments/{id}/similar?min_similarity=0.80` muestra también los que quedan por debajo con su puntuación. Mira dónde dejan de ser el mismo tema.
- **Misma afirmación** (consenso, 0,95): `/api/entities/{id}/consensus?threshold=0.90` en un concepto con muchas afirmaciones; si a 0,90 junta cosas distintas, 0,95 está bien.
- **Candidatos al extraer** (0,86) y **comprobación frente a estudios** (0,95): se notan en el resultado: conceptos repetidos tras extraer (umbral alto) o conceptos distintos fundidos en Revisión como «mismo concepto» (umbral bajo).

## 4. Qué no se ha podido hacer todavía

- La prueba con material real necesita tu material y tu clave de Anthropic: no se ha hecho. Todo lo anterior está probado con datos simulados (`tests/test_calibration.py`).
- Los trabajos lanzados **antes** de este cambio no tienen estimación guardada: la comparación de coste empieza a contar desde ahora. El coste real por tarea sí incluye todo lo anterior.
