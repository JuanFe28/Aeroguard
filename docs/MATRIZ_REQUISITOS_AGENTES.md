# Matriz de requisitos y evidencias — Agentes AeroGuard

Fecha de cierre: 2026-11-30
Rama de entrega: `release/aeroguard-entrega-final`

Esta matriz relaciona los requisitos académicos del módulo agéntico con su implementación real, la evidencia verificable y su estado final. El alcance es monitoreo civil, análisis administrativo, calidad de datos y supervisión humana. No incluye funciones ofensivas ni ejecución de acciones reales sobre aeronaves.

## 1. Matriz principal

| Requisito | Agente | Implementación | Evidencia | Estado |
|---|---|---|---|---|
| Dos agentes diferenciados y conectados | Ambos | Agente 1 Centinela (reactivo determinista) y Agente 2 Comandante (deliberativo HITL) conviven en `#/agent` y comparten handoff | `backend/app/services/sentinel_agent_service.py`, `backend/app/services/agent_graph_service.py`, `frontend/src/views/agent.view.js`; prueba `backend/tests/test_multi_agent_handoff.py` | Cumple |
| Percepción de datos operativos | Ambos | Agente 1 recibe telemetría/registros sintéticos; Agente 2 consulta BD, sensores, alertas, detecciones, ML y RAG mediante herramientas | `backend/app/services/agent_tools.py`, `POST /api/v1/agent/query`; prueba `backend/tests/test_agent_graph.py` | Cumple |
| Clasificación de riesgo explicable | Agente 1 | Cuatro metas deterministas + `risk_score`, evidencias y `human_review_required=true` | `POST /api/v1/agent/sentinel/evaluate`; tabla `sentinel_events`; `backend/tests/test_goal_based_agent.py` | Cumple |
| Análisis administrativo fundamentado | Agente 2 | Bucle `perceive → guardrail_in → retrieve_rag → agent_decide ↔ execute_tools → guardrail_out → persist_and_trace` | `backend/app/services/agent_graph_service.py`; trazas en `agent_traces` con nodos y spans | Cumple |
| Orquestación con LangGraph y fallback | Agente 2 | `StateGraph` real cuando `langgraph` está instalado; secuencia equivalente si falta la dependencia | Verificado en vivo: `engine=langgraph`; fallback probado en `backend/tests/test_agent_production_hardening.py` | Cumple |
| Recuperación semántica RAG | Agente 2 | Corpus C-UAS indexado en Qdrant embebido; backend NumPy de respaldo; purga de huérfanos | Verificado en vivo: `vector_backend=qdrant_embedded` y citas RAG; prueba `test_rag_orphan_pruning_on_deleted_document` | Cumple |
| Uso de herramientas verificables | Agente 2 | 19 herramientas de solo lectura/acción controlada; cada llamada queda en `tools_called` y spans | `POST /api/v1/agent/query`, panel LLMOps; `backend/tests/test_agent_graph.py` | Cumple |
| Memoria de corto y largo plazo | Agente 2 | Historial de sesión, resumen compactado y `AgentMemory` por sitio | `backend/app/services/agent_memory_service.py`; `GET /api/v1/agent/memory`; `backend/tests/test_agent_graph.py` | Cumple |
| Supervisión humana (HITL) | Agente 2 | Acciones de alto impacto se proponen y requieren aprobación; `human_review_required=true` | `backend/app/services/agent_actions_service.py`; `backend/tests/test_agent_actions_hitl.py`; UI de tarjetas HITL | Cumple |
| Kill Switch y autonomía dual | Ambos | Modo `supervised`/`autonomous` auditable y bloqueo inmediato global | `GET/PUT /api/v1/agent/kill-switch`, `GET/PUT /api/v1/agent/autonomy`; UI superior de `#/agent` | Cumple |
| Guardrails OWASP LLM06 | Agente 2 | Validación de entrada, inyección indirecta, RBAC, salidas cinéticas/secretos y grounding | `backend/app/services/agent_guardrails.py`; `backend/tests/test_agent_guardrails.py`; bloqueos visibles en LLMOps | Cumple |
| Funcionamiento sin proveedor LLM | Agente 2 | Modo determinista explícito cuando no hay clave o el proveedor falla; la app no se cae | Verificado en vivo: `provider=deterministic`, `engine=langgraph`, respuesta con herramientas reales; estado visible en UI | Cumple con limitación declarada |
| Observabilidad y LLMOps | Agente 2 | Trazas, latencias por nodo, tokens, costo, tasa de error, feedback y guardrails | `GET /api/v1/agent/llmops/summary`; panel LLMOps en `#/agent`; `backend/app/services/agent_llmops.py` | Cumple |
| Evaluación reproducible | Agente 2 | Suite de evaluación con casos y comparación histórica | `backend/app/services/agent_eval_service.py`; `GET /api/v1/agent/eval/latest` y `/eval/history` | Cumple |
| Interoperabilidad MCP | Agente 2 | Servidor MCP con herramientas, recursos y prompts; cliente JSON-RPC 2.0 | `backend/app/services/mcp_server.py`; `POST /api/v1/agent/mcp`; panel MCP en UI | Cumple |
| Handoff Agente 1 → Agente 2 | Ambos | Evento crítico del Centinela dispara análisis del Comandante con contexto sintético | Botón **Probar Flujo Agente 1 -> Agente 2**; `backend/tests/test_multi_agent_handoff.py` | Cumple |
| Interfaz comprensible para exposición | Ambos | Guía rápida de 3 pasos, navegación sin cortes, estados de modo y conexión visibles | `frontend/src/views/agent.view.js`, `frontend/src/assets/css/pages.css`, `docs/evidencias_entrega/` | Cumple |
| Arranque reproducible | Sistema | Script único que valida y levanta backend y frontend | `INICIAR_AEROGUARD.bat`, `scripts/expo_local.py` | Cumple |
| Pruebas automatizadas | Sistema | Backend y frontend sin fallos | `pytest backend/tests -q` → **220 passed**; `node --test tests/*.test.js` → **24 passed** | Cumple |
| Seguridad del repositorio | Sistema | Sin credenciales reales ni secretos versionados; análisis estático sin hallazgos medios/altos | Bandit sobre `backend/app`: **0 high, 0 medium, 7 low** (falsos positivos documentados); `.env`, `.local/` y `.venv/` fuera de Git | Cumple |

## 2. Hallazgos bajos de Bandit

| ID | Archivo | Motivo | Evaluación |
|---|---|---|---|
| B105 | `backend/app/api/v1/endpoints/auth.py:163` | Texto `'bearer'` interpretado como contraseña | Falso positivo: es el esquema HTTP Bearer |
| B110 | `backend/app/api/v1/endpoints/websocket.py:49` | `try/except/pass` al cerrar conexión | Intencional: cierre tolerante de WebSocket |
| B110 | `backend/app/services/agent_eval_service.py:799` | `try/except/pass` en limpieza | Intencional: no interrumpe la evaluación |
| B112 | `backend/app/services/agent_graph_service.py:1178` | `try/except/continue` al parsear JSON del modelo | Intencional: tolerancia a respuestas no estructuradas |
| B105 | `backend/app/services/agent_graph_service.py:1577` | `'True'` interpretado como contraseña | Falso positivo: valor booleano serializado |
| B105 | `backend/app/services/agent_graph_service.py:2286` | `'False'` interpretado como contraseña | Falso positivo: valor booleano serializado |
| B406 | `backend/app/services/report_generator_service.py:13` | Uso de `xml.sax.saxutils.escape` | Uso defensivo para escapar texto en reportes, no parsing de XML |

## 3. Limitaciones declaradas

- No hay proveedor LLM real configurado para la entrega. El Agente 2 opera en modo determinista verificable; no se presenta como inferencia de un modelo real.
- Los datos son sintéticos y el sistema no ejecuta operaciones reales sobre aeronaves.
- La evaluación es académica y no constituye certificación operativa.
- Qdrant y LangGraph están instalados y verificados en el entorno local; si faltaran, la aplicación conserva los fallbacks NumPy y secuencial.
