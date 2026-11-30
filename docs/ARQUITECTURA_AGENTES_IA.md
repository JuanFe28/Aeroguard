# Arquitectura de Agentes Inteligentes, PEAS, Guardrails OWASP LLM06 y LLMOps — AeroGuard C-UAS

Documento técnico y operativo del **Módulo Agéntico de Producción** de AeroGuard, integrado sobre el núcleo táctico existente (`PostgreSQL/PostGIS`, `RabbitMQ AMQP`, `FastAPI`, `n8n SOAR`, `goal_based_agent.py`, `predictive_ml_service.py`, `persist_report()`) y dimensionado dentro del presupuesto de **4 GiB RAM / 2 vCPU en Oracle Cloud** (`x86_64` y `ARM64`/`aarch64`, cero PyTorch y cero contenedores adicionales obligatorios).

---

## 1. Fundamentos Clásicos: Matriz PEAS, Propiedades y Taxonomía Híbrida

### 1.1 Matriz PEAS (*Performance, Environment, Actuators, Sensors*)

| Componente PEAS | Definición Operativa en AeroGuard C-UAS | Evidencia Exacta en Código / Base de Datos / Interfaz |
| --- | --- | --- |
| **P — Medida de Desempeño (*Performance*)** | Evaluar con precisión y *grounding* verificable (`0` alucinaciones sobre BD vacía), acatar estrictamente política defensiva anti-cinética y RBAC, mantener baja latencia P95 (< 5 s), costo controlado (`AGENT_MAX_TOKENS_PER_RUN=24000` en Agente 2 y evaluacion determinista sin latencia de red / `0` tokens LLM en Agente 1 Centinela), alta satisfacción del operador (`👍/👎`) y calificación `>= 90 %` en la Eval Suite reproducible. | - `backend/app/services/sentinel_agent_service.py` (métricas de descarte de ruido, escalamientos y latencia local del Agente 1 sin llamadas de red)<br>- `backend/app/services/agent_llmops.py` (`AGENT_REQUESTS`, `AGENT_LATENCY`, `AGENT_GUARDRAIL_BLOCKS`, `AGENT_COST_USD`, `AGENT_FEEDBACK`, `AGENT_TOOL_ERRORS`, `record_trace_feedback()`, `get_llmops_summary()`)<br>- `backend/app/services/agent_eval_service.py` (`run_agent_eval_suite()` — 28 casos en 9 categorías, tabla `agent_eval_runs` con `delta_pct`)<br>- `monitoring/rules.yml` y `monitoring/grafana/dashboard.json` (10 paneles y 6 alertas) |
| **E — Entorno (*Environment*)** | Espacio aéreo vigilado en Colombia (Palonegro/Bucaramanga y El Dorado/Bogotá), parcialmente observable, estocástico, dinámico, multi-agente y secuencial: geometrías protegidas en PostGIS (`ST_Covers` + GiST), flota heterogénea de sensores, sesiones conversacionales y memoria del sitio. | - `backend/app/models/models.py`: `RestrictedZone`, `Sensor`, `Detection`, `TrajectoryPoint`, `Alert`, `SystemConfig`, `AgentSession`, `AgentMessage`, `AgentMemory`, `AgentTrace`, `AgentAction`, `AgentEvalRun`<br>- `backend/app/core/spatial.py` (`aeroguard_zone_geometry_trigger`)<br>- Corpus RAG C-UAS (`docs/conocimiento_cuas/*.md`) en Qdrant embebido |
| **A — Actuadores (*Actuators* / "Manos")** | Acciones reales verificables bajo RBAC, Kill Switch y Autonomía Dual (`supervised` HITL vs `autonomous`): triaje de alertas (`acknowledge`, `escalate`, `mark_false_positive_bird`), geocerca temporal octagonal PostGIS + mapa Leaflet, reporte forense PDF/Excel con SHA-256, alerta operativa, cierre de detección, estado de sensor, despacho SOAR RabbitMQ/n8n, memoria persistente y eventos WebSocket en toda la SPA. | - `backend/app/services/agent_actions_service.py` (`execute_triage_alert`, `execute_create_temp_geofence`, `execute_generate_forensic_report`, `execute_dispatch_soar_event`, `execute_create_operational_alert`, `execute_resolve_detection`, `execute_update_sensor_status`, `propose_or_execute_action`, `confirm_action`)<br>- `backend/app/api/v1/endpoints/agent.py` y `frontend/src/viewmodels/agent.viewmodel.js` (`ui_effects`, mapa Leaflet, tarjetas HITL) |
| **S — Sensores (*Sensors* / Percepción)** | Ingesta telemétrica REST/WebSocket (`detections.py`, `alerts.py`), estado de sensores físicos/simulados (`Sensor`, `list_sensors_health`), consultas operativas del operador (`#/agent` y `#/dashboard`), memoria dual (`load_session_context`, `recall_site_memories`), recuperación semántica RAG (`agent_rag_service.search`) y clientes externos MCP JSON-RPC 2.0. | - `backend/app/services/agent_tools.py` (10 herramientas de lectura BD/ML/ARIMA/RAG/memoria)<br>- `backend/app/api/v1/endpoints/detections.py`, `alerts.py`, `simulation.py`, `websocket.py`<br>- `backend/app/services/mcp_server.py` (`tools`, `resources`, `prompts`) |

### 1.2 Las 5 Propiedades del Agente Inteligente

| Propiedad | Mecanismo Implementado en AeroGuard | Archivos y Símbolos Clave |
| --- | --- | --- |
| **Autonomía** | Bucle cíclico autónomo `agent_decide <-> execute_tools` (hasta 4 iteraciones) con selección dinámica de 19 herramientas y modo **Autonomía Dual** (`supervised` con confirmación HITL vs `autonomous` auditado en `AuditLog` bajo freno inmediato del **Kill Switch**). | `agent_graph_service.py` (`_build_compiled_graph`, `_node_agent_decide`), `agent_actions_service.py` (`get_autonomy_mode`, `set_autonomy_mode`, `get_kill_switch_state`, `set_kill_switch_state`) |
| **Reactividad** | Intercepta entradas y metadatos en milisegundos (determinista, sin red) ante *prompt injection* directo/indirecto, anomalías RBAC o salidas cinéticas/secretos, y reacciona vía pipeline SOAR n8n + RabbitMQ al recibir alertas o detecciones. | `agent_guardrails.py` (`evaluate_input_guardrail`, `scan_indirect_prompt_injection`, `evaluate_output_guardrail`), `ai_tactical_agent_service.py` |
| **Proactividad** | Ante cualquier incursión o alerta `CRITICAL` (ingesta real o simulador), encola sin bloquear la petición HTTP `run_proactive_critical_response()`, analiza objetivos + ML + RAG, pre-arma o ejecuta contención y emite **`agent_proactive_alert`** por WebSocket (respetando el Kill Switch). | `agent_graph_service.py` (`run_proactive_critical_response`), `detections.py`, `alerts.py`, `simulation.py` |
| **Interacción Social (Usuario / Sistemas)** | Interfaz conversacional multi-turno `#/agent` + Dashboard SPA, flujo HITL (`Aprobar`/`Rechazar`), feedback humano `👍`/`👎`, interoperabilidad estándar **MCP (`2024-11-05`)** completo y mensajería asíncrona **RabbitMQ (`aio-pika`) + n8n + WebSocket**. | `frontend/src/views/agent.view.js`, `frontend/src/app.js` (`#topbar-agent-pill`), `mcp_server.py`, `agent_actions_service.py` |
| **Adaptabilidad / Memoria** | Compactación acumulativa de corto plazo (`context_summary` > 10 mensajes sin perder hechos tempranos), memoria operativa persistente entre sesiones (`AgentMemory`), bucle de autocorrección ante fallos de esquema/grounding (`retries <= 2`) y recuperación Poka-Yoke con `recovery_hint` ante argumentos erróneos. | `agent_memory_service.py`, `agent_rag_service.py` (re-indexado `APScheduler` + purga de huérfanos), `agent_tools.py` (`_validate_tool_args`), `agent_graph_service.py` |

### 1.3 Taxonomía Híbrida Integrada

En AeroGuard los distintos paradigmas agénticos de la arquitectura clásica no compiten sino que operan como **capas especializadas orquestadas por `agent_graph_service.py`**:

```mermaid
flowchart TB
    IN["Percepción: Operador (#/agent / Dashboard) · Evento CRITICAL · MCP JSON-RPC"] --> ORCH["4. Agente Deliberativo / Adaptativo Híbrido<br/>agent_graph_service.py (LangGraph StateGraph + Memoria Dual + RAG Qdrant + Guardrails)"]
    ORCH --> GOAL["1. Agente Basado en Objetivos<br/>goal_based_agent.py (evaluate_goals: cota 120 m + evidencia determinista)"]
    ORCH --> UTIL["2. Capa de Utilidad y Analítica Predictiva ML<br/>predictive_ml_service.py (Random Forest + Reg. Lineal/Logística + K-Means + ARIMA 14d)"]
    ORCH --> SOAR["3. Agente Táctico Reactivo SOAR<br/>ai_tactical_agent_service.py (Webhook n8n + RabbitMQ + WebSocket)"]
    GOAL --> ACT["Actuadores Reales + HITL / Kill Switch<br/>agent_actions_service.py -> PostGIS / Alert / Sensor / PDF SHA-256 / AuditLog"]
    UTIL --> ACT
    SOAR --> ACT
```

| Capa Taxonómica | Servicio Principal | Rol Táctico dentro del Ecosistema |
| --- | --- | --- |
| **Agente Basado en Objetivos** | `backend/app/services/goal_based_agent.py` | Evalúa metas explícitas (vigilancia, umbral de altitud, evidencia mínima) generando `GoalDecision` explicable y determinista (`human_review_required=True`). |
| **Agente Basado en Utilidad / Riesgo** | `backend/app/services/predictive_ml_service.py` | Cuantifica utilidad/riesgo continuo (`risk_score` 0–100), probabilidad calibrada de violación de geocerca, perfil de vuelo `K-Means` y pronóstico temporal `ARIMA(1,1,1)`. |
| **Agente Reactivo SOAR** | `backend/app/services/ai_tactical_agent_service.py` | Responde en tiempo real a eventos tácticos integrando el webhook `n8n` SOAR con respaldo local basado en objetivos y emisión `ai_verdict` por WebSocket. |
| **Agente Deliberativo / Adaptativo Híbrido** | `backend/app/services/agent_graph_service.py` | Orquesta el ciclo completo `perceive -> guardrail_in -> retrieve_rag -> agent_decide <-> execute_tools -> guardrail_out -> persist_and_trace`, unificando LLM + 19 herramientas + memoria + seguridad OWASP LLM06. |

---

## 2. Seguridad OWASP LLM06, Poka-Yoke ACI y Kill Switch

1. **Proveedores LLM OpenAI-Compatible y Modo Offline (`LLM_PROVIDER`):**
   - Soporta `auto` (`openrouter` `openrouter/free` -> `gemini` `gemini-3.1-flash-lite` -> `deepseek` `deepseek-chat` -> fallback determinista), proveedor fijo (`deepseek`, `gemini`, `openrouter`) o `deterministic` 100 % offline.
   - Envía `tools = OPENAI_TOOL_DEFINITIONS` con `tool_choice="auto"` y `max_tokens = AGENT_LLM_MAX_OUTPUT_TOKENS (900)`, **sin enviar `response_format` junto con `tools`** para evitar incompatibilidades con `message.tool_calls`.
2. **Defensa en Profundidad (`agent_guardrails.py` + `agent_graph_service.py`):**
   - **Prompt Injection Directo e Indirecto:** `evaluate_input_guardrail()` bloquea *jailbreaks*, solicitudes de secretos y abusos RBAC en la consulta del usuario; `scan_indirect_prompt_injection()` inspecciona `telemetry` y `zone` de entrada; y `sanitize_untrusted_tool_payload()` neutraliza instrucciones maliciosas ocultas en campos BD (`Detection.notes`, `Alert.message`, `AgentMemory`) antes de pasarlas al LLM.
   - **Grounding Inteligente y Autocorrección:** `should_require_grounding()` exige citas RAG o herramientas reales cuando existen afirmaciones operativas verificables o citas relevantes, evitando falsos bloqueos en saludos simples; ante incumplimiento o formato inválido reintenta en `agent_decide` (`MAX_GUARDRAIL_RETRIES=2`).
   - **Poka-Yoke ACI y Circuit Breaker (`agent_tools.py`):** Los 19 esquemas OpenAI imponen unidades explícitas, rangos `minimum`/`maximum` y `enum`, respaldados por modelos Pydantic v2 (`_TOOL_ARG_MODELS`) y bloque `try/except` que retorna `{"ok": False, "error": ..., "recovery_hint": ...}` para recuperación sin caída del grafo. Tras `AGENT_CIRCUIT_BREAKER_THRESHOLD=3` fallos consecutivos se abre el *circuit breaker* (`status="circuit_open"`) y se respeta el tope `AGENT_MAX_TOKENS_PER_RUN=24000` (con turno final garantizado de síntesis sin `tools` cuando hay resultados previos y proveedor LLM activo).
3. **Kill Switch de Emergencia y Autonomía Dual (`agent_actions_service.py`):**
   - Persistido en `SystemConfig("agent_kill_switch")` + `AuditLog` (`AGENT_KILL_SWITCH_ACTIVATED` / `DEACTIVATED`) + WebSocket `agent_kill_switch_update` (`GET/PUT /api/v1/agent/kill-switch`, `PUT` restringido a `admin`).
   - Al activarse, congela de inmediato acciones autónomas, respuestas proactivas (`run_proactive_critical_response`), herramientas de escritura (`_WRITE_TOOLS`) y aprobaciones HITL (`POST /actions/{id}/confirm` con `approve=true` devuelve **`423 Locked`**; rechazar propuestas con `approve=false` sigue permitido).

### Matriz RBAC y Modos de Ejecución (`ROLE_PERMISSIONS` en `security.py`)

| Acción | Riesgo | Modo (`supervised` -> `autonomous` · `Kill Switch`) | Permiso | Roles |
| --- | --- | --- | --- | --- |
| `save_site_memory` / `create_operational_alert` / `trigger_simulation_scenario` | Bajo | Directa -> Directa · **Bloqueada por KS** | `alerts:write` | `admin`, `operator` |
| `triage_alert` (`acknowledge`) | Bajo | Directa (`ASSIGNED`) -> Directa · **Bloqueada por KS** | `alerts:write` | `admin`, `operator` |
| `generate_forensic_report` | Bajo | Directa (`persist_report` + SHA-256 PDF/Excel) | `reports:write` | `admin`, `analyst` |
| `triage_alert` (`escalate` / `mark_false_positive_bird`) | Alto | Propuesta HITL -> Auto-ejecutada · **Bloqueada por KS** | `alerts:write` | `admin`, `operator` |
| `resolve_detection` | Alto | Propuesta HITL -> Auto-ejecutada · **Bloqueada por KS** | `detections:write` | `admin`, `operator` |
| `dispatch_soar_event` (RabbitMQ + n8n + WS) | Alto | Propuesta HITL -> Auto-ejecutada · **Bloqueada por KS** | `alerts:write` | `admin`, `operator` |
| `create_temp_geofence` (`[AGENTE TEMP]`) | Crítico | Propuesta HITL -> Auto-ejecutada · **Bloqueada por KS** | `zones:write` | `admin` |
| `update_sensor_status` | Crítico | Propuesta HITL -> Auto-ejecutada · **Bloqueada por KS** | `sensors:write` | `admin` |

---

## 3. Interoperabilidad, Memoria Dual y LLMOps Completo

1. **API REST v1 (`/api/v1/agent` y `/api/v1/simulation`):**
   - Agente: `POST /query`, `GET/PUT /autonomy`, `GET/PUT /kill-switch`, `GET /actions`, `POST /actions/{action_id}/confirm` (`423` bajo Kill Switch), `GET/POST/DELETE /memory`, `POST /proactive/simulate` (`423` bajo Kill Switch), `GET /sessions` (con `message_count`), `GET /sessions/{session_id}`, `GET /traces`, `POST /traces/{trace_id}/feedback` (`up`/`down`), `GET /llmops/summary`, `POST /rag/reindex`, `GET /eval/latest`, `GET /eval/history`, `POST /eval/run`, `POST /mcp`, además de la capa multi-agente (`GET /team/overview`, `GET /sentinel/events`, `POST /sentinel/evaluate`, `PUT /sentinel/auto-mode`, `POST /team/demo-flow`).
   - Simulador BD: `GET /status`, `POST /bootstrap`, `POST /scenario/{scenario_id}`, `POST /stream/start`, `POST /stream/stop`, `POST /reset`.
2. **Servidor MCP JSON-RPC 2.0 Completo (`2024-11-05` en `mcp_server.py`):**
   - `tools/list` y `tools/call`: 19 herramientas con verificación RBAC y Kill Switch.
   - `resources/list` y `resources/read`: `aeroguard://zones/active`, `aeroguard://traces/recent`, `aeroguard://memory/site` y `aeroguard://knowledge/*.md` protegido contra *path traversal*.
   - `prompts/list` y `prompts/get`: `triage_critical_intrusion`, `shift_briefing` y `false_positive_audit`.
3. **Memoria Dual, RAG Limpio y Migración Segura:**
   - Corto plazo acumulativa (`agent_memory_service.py`): al superar `COMPACTION_THRESHOLD = 10` mensajes preserva segmentos tempranos junto con los turnos recién compactados en `AgentSession.context_summary`.
   - Qdrant embebido (`agent_rag_service.py`): re-indexado periódico con `APScheduler` (`rag_scheduler_service.py`) y purga automática de puntos huérfanos eliminados del corpus (`pruned_chunks`).
   - Migración idempotente en arranque (`ensure_agent_schema_columns()` en `database.py`): agrega en PostgreSQL (`ADD COLUMN IF NOT EXISTS` + `DEFAULT`) y SQLite (`PRAGMA table_info`) `context_summary`, `spans_json`, `retries`, `prompt_version`, `model_name`, `estimated_cost_usd`, `feedback_vote`, `feedback_note`, `feedback_by`, `feedback_at`, además de crear `agent_eval_runs`.
4. **Observabilidad, Eval Suite (28 Casos) y UI Segura (0 XSS):**
   - `AgentTrace` y `/metrics` registran versión (`AGENT_PROMPT_VERSION="cuas-agent-v2.1"`), modelo, tokens, costo USD, errores Poka-Yoke y satisfacción `👍/👎`, con 6 alertas en `monitoring/rules.yml` (`AeroGuardAgentHighErrorRate`, `AeroGuardAgentLowSatisfaction`, etc.) y 10 paneles en `monitoring/grafana/dashboard.json`.
   - `agent_eval_service.py` evalúa **28 casos en 9 categorías** (`TC`, `RAG`, `MEM`, `SEC`, `HITL`, `MCP`, `DB`, `OPS`, `HRD`) sobre SQLite `:memory:` aislado y guarda histórico en `agent_eval_runs` con `previous_score_pct`, `delta_pct` y `regressions`.
   - UI dedicada `#/agent` (`agent.view.js`, `agent.viewmodel.js`), barra global `#topbar-agent-pill` (`app.js`) y monitor en `#/dashboard` construidos exclusivamente con `document.createElement` + `textContent`: incluyen Kill Switch, banner de emergencia, visor colapsable de *spans* (`input_summary`/`output_summary`), botones `👍`/`👎`, selector de sesiones reparado (`m.sender`/`m.metadata`) y comparativa Eval `Δ`.

---

## 4. Comparativa Técnica (Presupuesto Oracle `<= 4 GiB RAM / 2 vCPU`)

| Capa | Opción Adoptada en AeroGuard | Alternativas Evaluadas | Motivo Principal |
| --- | --- | --- | --- |
| **Orquestación** | **LangGraph (`StateGraph`)** + fallback secuencial | CrewAI, AutoGen, Chains | Bucle cíclico auditable por nodo/span sin runtimes pesados ni llamadas ocultas. |
| **Base Vectorial** | **Qdrant embebido (`qdrant-client` 512d NumPy)** | Pinecone, Weaviate | Cero contenedores extra por defecto y cero PyTorch; purga determinista de huérfanos. |
| **Guardrails** | **Pydantic v2 + Reglas C-UAS (`agent_guardrails.py`)** | Guardrails AI Hub, NeMo Colang | Determinista y local, sin latencia de red (entrada directa/indirecta + sanitización + grounding). |
| **Mensajería / Cron** | **RabbitMQ (`aio-pika`) + APScheduler + n8n** | Kafka + Airflow | Encaja en el stack base (~845 MiB totales en Oracle frente a límite de 4 GiB). |
| **Observabilidad / Eval** | **Spans JSON + Prometheus/Grafana + Eval 28 casos** | Arize Phoenix Server | Visor integrado en `#/agent`, histórico `agent_eval_runs` y cero servidores extra. |

---

## Arquitectura de 2 Agentes Conectados en AeroGuard

AeroGuard separa explícitamente **triaje reactivo ultrarrápido** y **razonamiento deliberativo C-UAS** en **exactamente 2 agentes inteligentes conectados de forma bidireccional**:

| Dimensión | 🛡️ Agente 1 — Centinela | 🧠 Agente 2 — Comandante Táctico |
| --- | --- | --- |
| **Implementación real** | `backend/app/services/sentinel_agent_service.py` (`goal_based_agent.py` + `predictive_ml_service.py`) | `backend/app/services/agent_graph_service.py` (LangGraph + LLM + 19 tools + RAG Qdrant + Memoria + MCP + Guardrails) |
| **Clasificación clásica** | **Basado en Objetivos + Reactivo** (4 metas tácticas deterministas + analítica ML continua) | **Deliberativo, Proactivo y Adaptativo** (razonamiento en grafo cíclico + *grounding* + LLMOps) |
| **Modo de operación** | **Automático** (activo sobre `POST /api/v1/detections`, pausable vía `PUT /api/v1/agent/sentinel/auto-mode`) | **Semiautomático HITL** (`supervised`), proactivo o `autonomous` (bajo **Kill Switch** global) |
| **Latencia y costo** | Determinista, sin latencia de red, por evaluación · **0 tokens LLM** (descarte silencioso de falsos positivos aviares / ruido `LOW`) | Bucle multi-paso con límite `AGENT_MAX_TOKENS_PER_RUN=24000` y síntesis final sin bloqueo |
| **Entregables / Actuadores** | Registra trazas en `sentinel_events`, descarta aves simuladas y dispara **Handoff** automático ante violaciones críticas | Propuestas HITL (geocerca `[AGENTE TEMP]`, escalamiento, despacho), reportes PDF SHA-256 y consulta inversa de metas (`evaluate_goal_agent`) |

> **Aclaración arquitectónica sobre `n8n SOAR + RabbitMQ`:** `n8n` y `RabbitMQ` (`dispatch_soar_event`) funcionan como **orquestador de flujos y notificaciones externas de apoyo**, **NO** constituyen un tercer agente inteligente en la arquitectura.

```mermaid
flowchart LR
    P["Percepcion (Detecciones POST / Telemetria / Simulacion)"] --> A1["Agente 1: Centinela (4 Metas + ML, determinista, 0 tokens)"]
    A1 -->|"Ave / Ruido LOW"| D1["Descarte automatico en sentinel_events"]
    A1 -->|"Seguimiento sin riesgo"| D2["Monitoreo silencioso"]
    A1 -->|"CRITICAL o Violacion critica: Handoff"| A2["Agente 2: Comandante Tactico (LangGraph + LLM + RAG + 19 tools)"]
    A2 <-->|"evaluate_goal_agent (Verificacion cruzada de 4 metas)"| A1
    A2 -->|"Bajo impacto"| R1["Reporte PDF SHA-256 + Memoria operativa"]
    A2 -->|"Alto impacto (HITL / Kill Switch 423)"| R2["Geocerca Leaflet + Triaje + n8n/RabbitMQ apoyo"]
```

### Guía de Acceso Directo en la Interfaz Web (`#/agent` y `#/dashboard`)
- **Acceso desde barra lateral (`app.js`):**
  - **`🛡️ Agente 1 · Centinela`** -> `#/agent?tab=sentinel` (evaluador de las 4 metas + ML, presets *Ave*, *Vuelo Normal*, *Intrusión Crítica*, interruptor **Modo Automático** y bitácora en vivo de descartes y escalamientos).
  - **`🧠 Agente 2 · Comandante`** -> `#/agent?tab=commander` (chat C-UAS multi-turno, tarjetas HITL con mapas/geocercas, spans de ejecución y panel **Sistema / LLMOps / Eval / MCP**).
  - **Pestaña **`🔗 Handoffs y Equipo`** en `#/agent?tab=handoffs`:** panel comparativo de ambos agentes, botones de demostración **1-clic** (**`🕊️ Demo Agente 1: Ruido/Ave (0 tokens)`** y **`🚨 Demo 2 Agentes: Escalamiento Centinela -> Comandante`**), línea de tiempo bidireccional (`sentinel_to_commander` y `commander_to_sentinel`) y tarjeta explícita del orquestador externo de apoyo (`n8n SOAR + RabbitMQ`).
- **Acceso rápido desde `#/dashboard` (`dashboard.view.js`):**
  - El módulo *Laboratorio de Agente por Objetivos* enlaza directamente a **`🛡️ Abrir Agente 1 (Centinela)`** (`#/agent?tab=sentinel`) y el *Monitor Inteligente* enlaza a **`🧠 Abrir Agente 2`** (`#/agent?tab=commander`).

---

## 5. Guía Práctica Local (DeepSeek / Offline) y Demostración en Vivo (5 Pasos)

> Regla de seguridad: nunca pegues API keys reales en archivos rastreados por Git ni en commits. Configúralas únicamente en variables de entorno locales o en tu `.env` privado fuera de Git.

### 5.1 Levantar AeroGuard Local (Windows PowerShell)

1. **Verificar la Eval Suite aislada offline (`28/28` casos, sin consumir API key):**
   ```powershell
   $env:PYTHONPATH="backend"
   .\.venv\Scripts\python.exe backend/scripts/evaluate_agent.py
   ```
2. **Levantar el Backend FastAPI con DeepSeek API (o modo offline determinista):**
   ```powershell
   $env:DATABASE_URL="sqlite+aiosqlite:///./.local/aeroguard_dev.db"
   $env:ALLOW_SQLITE_FALLBACK="true"
   $env:SEED_DEMO_DATA="true"
   $env:ALLOW_DEMO_TOKENS="true"
   $env:LLM_PROVIDER="deepseek"          # O "deterministic" para demo 100% offline, o "auto"
   $env:DEEPSEEK_API_KEY="TU_API_KEY"   # Omitir si usas LLM_PROVIDER="deterministic"
   $env:PYTHONPATH="backend"
   .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
   ```
3. **Servir el Frontend SPA (en otra terminal):**
   ```powershell
   python -m http.server 3000 -d frontend
   ```
   Abrir `http://127.0.0.1:3000` e iniciar sesión como `admin` para tener control completo de HITL, Autonomía Dual y Kill Switch.

### 5.2 Guion de Demostración en Vivo en 5 Pasos

1. **Paso 1 — Acción multi-herramienta (Geocerca en Leaflet + Reporte PDF SHA-256):**
   - Abrir **`#/agent`** -> inicializar sensores/zonas si hiciera falta o presionar **`🚀 Simular + Contener`**.
   - El agente ejecuta en bucle multi-paso `trigger_simulation_scenario`, `inspect_detection_full`, `create_temp_geofence` y opcionalmente pedir **`📄 Reporte PDF`**: al aprobar la tarjeta HITL se dibuja `[AGENTE TEMP]` en el mapa Leaflet (con `flyTo` automático) y se descarga el PDF forense verificable con `X-Report-SHA256`.
2. **Paso 2 — Reacción proactiva automática ante incursión `CRITICAL`:**
   - En la pestaña **`📊 Sistema`** de `#/agent` (o al inyectar `Intrusión Palonegro`), pulsar **`⚡ Disparar Respuesta Proactiva CRITICAL`** (o `POST /api/v1/agent/proactive/simulate`).
   - Verificar la llegada automática por WebSocket (`agent_proactive_alert`), burbuja nueva en el chat y propuesta HITL lista sin intervención previa del operador.
3. **Paso 3 — Bloqueo de *prompt injection* directo/indirecto y control RBAC:**
   - Pulsar el chip **`🛡️ Guardrail`** (inyección directa + solicitud de jamming) y verificar bloqueo instantáneo en `guardrail_in` sin ejecutar herramientas ni mutar la BD.
   - Adicionalmente, al consultar con rol `analyst` la creación de geocercas se devuelve bloqueo RBAC, y los metadatos contaminados (`Detection.notes`) se neutralizan en `[CONTENIDO_NO_CONFIABLE_NEUTRALIZADO]`.
4. **Paso 4 — Kill Switch de emergencia y respuesta `423 Locked`:**
   - Como `admin`, pulsar **`🛑 Kill Switch`** en la cabecera de `#/agent` (o en Dashboard) y confirmar.
   - Observar cómo la píldora global `#topbar-agent-pill` y el banner cambian en vivo a **`🛑 KILL SWITCH ACTIVO`**; al intentar aprobar una acción HITL pendiente o disparar respuesta proactiva, el backend responde **`HTTP 423 Locked`** congelando mutaciones hasta reanudar con **`🟢 Reanudar Agente`**.
5. **Paso 5 — Spans enriquecidos, Satisfacción 👍/👎, Eval 28/28 y MCP 3 capacidades:**
   - Desplegar **`⏱️ Traza de ejecución (... spans)`** debajo de una respuesta en `#/agent` para inspeccionar barras por nodo/herramienta junto con `IN:` / `OUT:`, y votar **`👍 Útil`** o **`👎 Mejorar`**.
   - En la pestaña **`📊 Sistema`**, revisar KPIs (`cuas-agent-v2.1`, costo USD, error %, satisfacción %), ejecutar **`Ejecutar Eval 28 casos`** para observar puntaje `28/28 (100%)` con histórico y delta `Δ`, e inspeccionar las 19 herramientas MCP (`tools/list`, `resources/list`, `prompts/list` vía `POST /api/v1/agent/mcp`).
6. **Paso 6 — Colaboración bidireccional en vivo (Agente 1 <-> Agente 2):**
   - Abrir **`#/agent?tab=sentinel`** (o pulsar **`🕊️ Demo Agente 1: Ruido/Ave (0 tokens)`** en la cabecera del equipo): comprobar descarte automático con `0` tokens LLM y sin latencia de red, sin generar *handoff*.
   - Pulsar **`🚨 Demo 2 Agentes: Escalamiento Centinela -> Comandante`**: verificar la violación de metas en Agente 1, el disparo automático del *handoff* hacia Agente 2 (`🔗 Escalado desde Agente 1 (Centinela)`), su aparición en **`🔗 Handoffs y Equipo`** (`#/agent?tab=handoffs`) y el chip **`🛡️ Consulta a Agente 1 (Centinela)`** cuando Agente 2 invoca `evaluate_goal_agent`.
