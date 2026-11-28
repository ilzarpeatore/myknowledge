/** What each system check means for you, and what to do about it. */
export const HEALTH_ADVICE: Record<string, { problem: string; todo: string }> = {
  worker: {
    problem: "El procesador de documentos no está funcionando: lo que subas no se procesa.",
    todo: "En el VPS: docker compose up -d worker (y mira sus registros con docker compose logs worker).",
  },
  queue: {
    problem: "Hay trabajos esperando mucho rato o que han fallado.",
    todo: "Mira abajo, en «Últimos trabajos», cuál ha fallado y por qué; desde la Biblioteca puedes reprocesar la fuente.",
  },
  sources: {
    problem: "Algunas fuentes llevan horas procesándose.",
    todo: "En la Biblioteca, menú ⋯ → «Reprocesar». Si se repite, revisa el procesador.",
  },
  disk: {
    problem: "Queda poco espacio en el disco del servidor.",
    todo: "Elimina definitivamente lo que no necesites de la papelera de la Biblioteca o amplía el disco del VPS.",
  },
  backup: {
    problem: "No consta ninguna copia de seguridad reciente.",
    todo: "Revisa que la copia programada (scripts/backup.sh) se ejecute en el VPS: DEPLOYMENT.md, apartado de copias.",
  },
  ai_budget: {
    problem: "El gasto de IA del mes está cerca del límite (o lo ha superado: los trabajos de IA se paran).",
    todo: "Sube el límite en Ajustes → IA, o espera al mes que viene.",
  },
};

/** Background jobs in words. */
export const JOB_KIND: Record<string, string> = {
  "source.extract": "Extraer el texto", "source.embed": "Preparar la búsqueda por significado",
  "source.references": "Detectar referencias", "source.chapters": "Detectar capítulos",
  "source.extract_knowledge": "Extraer conocimiento (IA)", "source.analyze": "Cruzar con la biblioteca (IA)",
  "source.youtube": "Descargar de YouTube", "analysis.check_entity": "Comprobar con estudios (IA)",
  "entity.compare": "Comparar explicaciones (IA)", "entity.propose_relationships": "Proponer relaciones (IA)",
  "ai.query": "Responder una pregunta (IA)", "study.flashcards": "Tarjetas con IA", "study.quiz": "Cuestionario (IA)",
  "concept.define": "Definir un concepto (IA)", "concepts.classify": "Poner ramas a conceptos (IA)",
};
export const jobKind = (k: string) => JOB_KIND[k] ?? k;
