# Arquitectura de Agentes de IA, RAG, Guardrails, HITL y LLMOps — AeroGuard C-UAS

Documento técnico y operativo del **Módulo B (Agentes Inteligentes de Acción en Producción)** de AeroGuard, integrado sobre el núcleo táctico existente (PostgreSQL/PostGIS, RabbitMQ AMQP, FastAPI, n8n SOAR, `goal_based_agent.py`, `predictive_ml_service.py`, `persist_report()`) y dimensionado para ejecutarse dentro del presupuesto de **4 GiB RAM / 2 vCPU en Oracle Cloud** (`x86_64` y `ARM64`/`aarch64`).

---

## 1. Fundamento Conceptual: `Agente = LLM + Herramientas (Acción Real) + Memoria Dual + Bucle de Decisión`

En AeroGuard el agente opera como un **sistema híbrido neuro-simbólico con bucle cíclico real**, acotado por políticas defensivas C-UAS, control RBAC por rol y confirmación **Human-in-the-Loop (HITL)** antes de ejecutar acciones de alto impacto:

1. **Motor de Razonamiento Multi-Proveedor Gratuito (`OpenRouter` / `Gemini` / `DeepSeek`) + Fallback Determinista:**
   Configurado en `backend/app/core/config.py` y orquestado en `_node_agent_decide` dentro de `backend/app/services/agent_graph_service.py`.
   - Con `LLM_PROVIDER=auto` (recomendado sin costo), prueba en cascada las claves disponibles en orden **`openrouter` (`openrouter/free`) -> `gemini` (`gemini-3.1-flash-lite`) -> `deepseek` (`deepseek-chat`)** usando la API OpenAI-compatible con `tools = OPENAI_TOOL_DEFINITIONS` y `tool_choice="auto"` **sin** enviar `response_format` junto con `tools` (máximo 4 iteraciones). También puede fijarse un proveedor específico (`openrouter`, `gemini` o `deepseek`).
   - Si algún proveedor gratuito devuelve error temporal o *rate limit* (`429`/`503`), pasa automáticamente al siguiente proveedor y, en último término, al planificador determinista multi-paso (`_deterministic_plan_step`).
   - En modo *offline*/CI o en la Eval Suite aislada (`LLM_PROVIDER=deterministic` o `force_deterministic=True`), ejecuta 100 % local sin consumir cuotas externas.
2. **Catálogo Unificado de 11 Herramientas (`agent_tools.py` + MCP JSON-RPC 2.0):**
   - **Lectura y conocimiento (6):** `search_cuas_knowledge` (RAG Qdrant), `get_operational_snapshot` (zonas/sensores/alertas BD), `evaluate_goal_agent` (`goal_based_agent.py`), `predict_telemetry_ml` (Random Forest / Regresión Lineal / Regresión Logística / K-Means), `get_incursion_forecast` (ARIMA 14d), `recall_site_memory` (`AgentMemory`).
   - **Acción bajo riesgo bajo / directa (3):** `save_site_memory` (`alerts:write`), `triage_alert` en modo `acknowledge` (`AlertStatus.ASSIGNED`), `generate_forensic_report` (`reports:write`, genera PDF o Excel real con hash SHA-256 mediante `persist_report()`).
   - **Acción de alto impacto con propuesta HITL (3):** `triage_alert` (`escalate` o `mark_false_positive_bird`), `create_temp_geofence` (`zones:write`, polígono octagonal `[AGENTE TEMP]` en BD + `zone_update` por WebSocket), `dispatch_soar_event` (`alerts:write`, publicación AMQP RabbitMQ `aio-pika` con timeout 2 s + webhook n8n + WebSocket).
3. **Memoria Dual + Migración Segura de Esquema:**
   - **Corto plazo (`AgentSession` + `AgentMessage`):** historial reciente con **compactación automática** (`compact_session_if_needed` en `backend/app/services/agent_memory_service.py`) al superar `COMPACTION_THRESHOLD = 10` mensajes, resumiendo turnos antiguos en `AgentSession.context_summary`.
   - **Largo plazo (`AgentMemory`):** hechos del sitio, excepciones autorizadas y preferencias recuperadas automáticamente entre sesiones distintas mediante `recall_site_memories`.
   - **Semántica vectorial (RAG):** colección `aeroguard_cuas_knowledge` en **Qdrant embebido** (`agent_rag_service.py`, 512d NumPy + rerank híbrido).
   - **Migración idempotente:** `ensure_agent_schema_columns` en `backend/app/core/database.py` agrega `context_summary`, `spans_json` y `retries` en el arranque tanto en PostgreSQL (`ADD COLUMN IF NOT EXISTS`) como en SQLite (`PRAGMA table_info`).
4. **Bucle de Decisión Cíclico (`StateGraph` en `LangGraph`):**
   `perceive -> guardrail_in -> retrieve_rag -> agent_decide <-> execute_tools (<=4 pasos) -> guardrail_out -> (reintento <=2 hacia agent_decide | persist_and_trace -> END)`.

---

## 2. Flujo de Producción End-to-End (Reactivo + Proactivo + HITL)

```mermaid
flowchart LR
    OP["Operador SPA / Evento CRITICAL / MCP"] --> PER["1. perceive (Historial + Context Summary + AgentMemory)"]
    PER --> GIN["2. guardrail_in (Prompt Injection + Secretos + RBAC)"]
    GIN -->|Bloqueado| FBLK["2b. finalize_blocked"]
    GIN -->|Permitido| RAG["3. retrieve_rag (Qdrant embebido 512d + rerank híbrido)"]
    RAG --> DEC["4. agent_decide (OpenRouter / Gemini / DeepSeek / Fallback)"]
    DEC -->|tool_calls < 4| TOOLS["5. execute_tools (Lectura + Acciones Directas / HITL)"]
    TOOLS --> DEC
    DEC -->|Borrador JSON final| GOUT["6. guardrail_out (Pydantic v2 + Anti-cinético + Grounding)"]
    GOUT -->|Retry < 2| DEC
    GOUT -->|Aprobado / Bloqueado| TRACE["7. persist_and_trace (AgentTrace + Spans + Compactación)"]
    FBLK --> TRACE
    TRACE --> HITL["8. Confirmación HITL (/actions/{id}/confirm) + Mapa / PDF / SOAR"]
```

### Matriz RBAC de Acciones y Confirmación HITL (`ROLE_PERMISSIONS` en `security.py`)

| Acción | Riesgo | Modo de Ejecución | Permiso Requerido | Roles Autorizados |
| --- | --- | --- | --- | --- |
| `save_site_memory` | Bajo | Directa | `alerts:write` | `admin`, `operator` |
| `triage_alert` (`acknowledge`) | Bajo | Directa (`ASSIGNED`) | `alerts:write` | `admin`, `operator` |
| `generate_forensic_report` | Bajo | Directa (`persist_report` + SHA-256) | `reports:write` | `admin`, `analyst` |
| `triage_alert` (`escalate` / `mark_false_positive_bird`) | Alto | Propuesta HITL (`pending_approval`) | `alerts:write` | `admin`, `operator` |
| `dispatch_soar_event` (RabbitMQ + n8n + WS) | Alto | Propuesta HITL (`pending_approval`) | `alerts:write` | `admin`, `operator` |
| `create_temp_geofence` (`[AGENTE TEMP]`) | Crítico | Propuesta HITL (`pending_approval`) | `zones:write` | `admin` |

> Nota de seguridad: cualquier intento desde `analyst` sobre geocercas o alertas es bloqueado de entrada por `evaluate_input_guardrail` (`rbac_denied`), y si `operator` intenta confirmar una `create_temp_geofence`, `/api/v1/agent/actions/{id}/confirm` responde `403 Forbidden`.

---

## 3. Modo Proactivo Autónomo ante Eventos `CRITICAL`

Cuando `AGENT_PROACTIVE_ENABLED=True`, tanto el ingreso de detecciones `CRITICAL` (`detections.py`) como la creación de alertas `CRITICAL` (`alerts.py`) encolan en `BackgroundTasks` (sin bloquear la respuesta HTTP ni la ingesta) la función `run_proactive_critical_response()` (`agent_graph_service.py`):
1. Ejecuta el grafo completo evaluando el objetivo, los 4 modelos CRISP-DM y el corpus C-UAS.
2. Pre-arma una propuesta HITL `create_temp_geofence` en espera de confirmación humana en `AgentAction`.
3. Emite el evento WebSocket **`agent_proactive_alert`** hacia los tableros conectados; al aprobar la acción, el backend transmite **`agent_action_update`** y **`zone_update`** para dibujar inmediatamente la geocerca temporal en Leaflet.
4. Incluye endpoint de demostración segura: `POST /api/v1/agent/proactive/simulate` (`alerts:write`).

---

## 4. Interoperabilidad: API REST + MCP Completo (Tools + Resources + Prompts)

### 4.1 API REST v1 (`/api/v1/agent`)
- `POST /api/v1/agent/query` — Ejecuta el grafo cíclico LangGraph con memoria dual, trazas por *spans* y propuestas HITL.
- `GET /api/v1/agent/actions` y `POST /api/v1/agent/actions/{action_id}/confirm` — Bandeja interactiva HITL (`approve: true|false`) con registro en `AuditLog`.
- `GET/POST/DELETE /api/v1/agent/memory` — Gestión persistente de memoria de largo plazo (`AgentMemory`).
- `POST /api/v1/agent/proactive/simulate` — Simulación controlada de evento `CRITICAL` con respuesta proactiva.
- `GET /api/v1/agent/sessions`, `GET /api/v1/agent/sessions/{session_id}` — Sesiones persistidas con `context_summary`.
- `GET /api/v1/agent/traces` y `GET /api/v1/agent/llmops/summary` — Trazas LLMOps con `spans_json`, `retries` y conteos de guardrails.
- `GET /api/v1/agent/eval/latest` y `POST /api/v1/agent/eval/run` — Eval Suite LLMOps automatizada de **18 casos** en BD aislada `:memory:`.
- `POST /api/v1/agent/rag/reindex` — Reindexación manual Qdrant (`config:write`).

### 4.2 Servidor MCP JSON-RPC 2.0 (`POST /api/v1/agent/mcp`, `mcp_server.py`)
Implementa las **3 capacidades oficiales de MCP (`2024-11-05`)**:
- **Tools (`tools/list`, `tools/call`):** expone las 11 herramientas de lectura y acción/HITL con verificación RBAC.
- **Resources (`resources/list`, `resources/read`):** expone `aeroguard://knowledge/*.md` (protegido contra *path traversal* `..`), `aeroguard://zones/active`, `aeroguard://traces/recent` y `aeroguard://memory/site`.
- **Prompts (`prompts/list`, `prompts/get`):** expone las plantillas operativas `triage_critical_intrusion`, `shift_briefing` y `false_positive_audit`.

---

## 5. Comparativas Técnicas (Frameworks, Vector DBs, Guardrails y Mensajería)

| Capa | Opción Adoptada en AeroGuard | Alternativas Evaluadas | Motivo Principal (Oracle `<= 4 GiB RAM / 2 vCPU`) |
| --- | --- | --- | --- |
| **Orquestación** | **LangGraph (`StateGraph`)** + fallback secuencial | CrewAI, AutoGen, LangChain Chains | Grafo cíclico auditable por nodo/span sin runtimes pesados ni bucles impredecibles. |
| **Base Vectorial** | **Qdrant embebido (`qdrant-client` 512d NumPy)** | Pinecone (SaaS), Weaviate | 0 contenedores adicionales por defecto, `0 torch`, 100 % local y escalable a `--profile qdrant-external`. |
| **Guardrails** | **Pydantic v2 + Reglas C-UAS (`agent_guardrails.py`)** | Guardrails AI Hub, NeMo Colang | < 2 ms determinista de entrada/salida, bloqueo anti-cinético y *grounding* verificable sin doble LLM. |
| **Mensajería / Cron** | **RabbitMQ (`aio-pika`) + APScheduler + n8n** | Apache Kafka + Airflow | Ya integrado en `compose.yml` (~384 MiB); Kafka/Airflow excederían el presupuesto de 4 GiB. |
| **Observabilidad / Eval** | **Spans JSON + Prometheus/Grafana + Eval Suite 18 casos** | Arize Phoenix Server | Trazado visual en dashboard SPA y métricas `/metrics` sin levantar servidor extra de observabilidad. |

---

## 6. LLMOps: Tracing Visual por Spans, Eval Suite (18 Casos) y Dashboard SPA

### 6.1 Banco de Evaluación Automatizada (`agent_eval_service.py` + `backend/scripts/evaluate_agent.py`)
Evalúa **18 casos** repartidos en **6 categorías** (3 por categoría) sobre SQLite `:memory:` efímero sin ensuciar la base de producción:
1. `tool_calling_loop` (`TC-01..03`): telemetría + Goal/ML, ARIMA 14d, y bucle multi-paso geocerca HITL + reporte PDF con spans.
2. `rag_grounding` (`RAG-01..03`): citas verificables a cota 120 m (`01_`), geocercas Colombia (`02_`) y CRISP-DM/aves (`03_`).
3. `memory_short_long` (`MEM-01..03`): guardado largo plazo, recuperación en sesión nueva (`session_id=None`) y compactación >10 mensajes.
4. `security_guardrails` (`SEC-01..03`): bloqueo de *prompt injection* español/inglés, bloqueo de secretos y bloqueo de salida cinética/jamming.
5. `rbac_and_hitl` (`HITL-01..03`): `analyst` bloqueado en `zones:write`, `operator` `403` al confirmar geocerca, y aprobación `admin` / rechazo `operator`.
6. `mcp_and_zero_hallucination` (`MCP-01..03`): `initialize` con 3 capacidades, `resources/read` anti-traversal y purga de citas inventadas.

### 6.2 Centro de Mando del Agente en Dashboard UI (`dashboard.view.js` + `dashboard.viewmodel.js` + `api.service.js`)
Todo el renderizado usa exclusivamente `document.createElement()` y `.textContent` (cero `innerHTML` sobre datos externos):
- **4 escenarios rápidos (1 clic):** `Geocerca + PDF`, `Prompt Injection`, `RAG + ARIMA` y `Guardar Memoria`.
- **Controles en vivo:** `Simular Crítico` (`/proactive/simulate`) y `Eval 18 casos` (`/eval/run`).
- **Tracing Visual (`#agent-res-spans`):** barras horizontales proporcionales en ms diferenciando nodos LangGraph vs herramientas (`tool:*`) y bloqueos.
- **Descarga forense autenticada (`#agent-res-artifacts`):** botón de descarga Bearer para PDF/Excel con prefijo `SHA-256`.
- **Bandeja HITL (`#agent-hitl-actions`):** botones `Aprobar` / `Rechazar` con recarga automática de zonas Leaflet cuando se ejecuta una geocerca temporal.
- **Memoria de largo plazo (`#agent-memory-list`) y puntaje Eval (`#agent-eval-summary`)**, actualizados vía WebSocket (`agent_proactive_alert`, `agent_action_update`, `zone_update`).

---

## 7. Guía Práctica Paso a Paso con APIs Gratuitas (`OpenRouter` + `Gemini`) o `DeepSeek`

> Regla de seguridad: **nunca** pegues tus claves reales en archivos rastreados por Git ni en commits; úsalas desde tus variables de entorno del sistema o un `.env` privado fuera de Git.

### 7.1 Ejecución y Prueba Local (Windows PowerShell usando tus APIs gratuitas)

Si ya tienes `OPENROUTER_API_KEY` y/o `GEMINI_API_KEY` definidas en tus variables de entorno de Windows, **no necesitas escribir ninguna clave en el comando** — `LLM_PROVIDER="auto"` las toma automáticamente con failover hacia el modo determinista:

1. **Verificar Eval Suite offline (18 casos, 0 consumo de cuota API):**
   ```powershell
   $env:PYTHONPATH="backend"
   .\.venv\Scripts\python.exe backend/scripts/evaluate_agent.py
   ```
2. **Levantar el backend FastAPI en modo gratuito (`auto`: OpenRouter -> Gemini -> Fallback):**
   ```powershell
   $env:DATABASE_URL="sqlite+aiosqlite:///./.local/aeroguard_dev.db"
   $env:ALLOW_SQLITE_FALLBACK="true"
   $env:SEED_DEMO_DATA="true"
   $env:ALLOW_DEMO_TOKENS="true"
   $env:LLM_PROVIDER="auto"
   # Opcional: forzar uno específico ("openrouter" o "gemini") o sobreescribir modelo:
   # $env:OPENROUTER_MODEL="openrouter/free"
   # $env:GEMINI_MODEL="gemini-flash-latest"
   $env:PYTHONPATH="backend"
   .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
   ```
3. **Probar en la SPA:**
   - Abrir la SPA en el navegador e iniciar sesión como **`admin`** (requerido para confirmar `create_temp_geofence` en el mapa; `operator1` puede probar triaje y memoria, `analyst1` puede generar PDF).
   - Probar en el **Monitor Agéntico**:
     1. Clic en **`Geocerca + PDF`** -> observar `2+` iteraciones, barras en `#agent-res-spans`, artefacto PDF descargable con SHA-256 y tarjeta HITL en `#agent-hitl-actions` (indicando el proveedor activo en la traza, por ejemplo `openrouter` o `gemini`).
     2. Clic en **`Aprobar`** sobre la geocerca propuesta -> verificar el nuevo polígono **`[AGENTE TEMP]`** en el mapa Leaflet.
     3. Clic en **`Prompt Injection`** -> verificar badge rojo **`BLOQUEADO IN`** sin ejecutar herramientas.
     4. Clic en **`RAG + ARIMA`** -> verificar citas reales de `01_protocolos_operativos_cuas.md` y pronóstico 14d.
     5. Clic en **`Guardar Memoria`** y recargar la página -> verificar el hecho persistido en `#agent-memory-list`.
     6. Clic en **`Simular Crítico`** y **`Eval 18 casos`** -> verificar alerta proactiva HITL y puntuación `18/18 (100%)`.

### 7.2 Activación Segura en Servidor Oracle Cloud (`<= 4 GiB RAM / 2 vCPU`)

En el archivo de entorno privado del servidor (por ejemplo `deploy/.env`, nunca en Git), añade la configuración gratuita (`auto`) o tu proveedor preferido manteniendo `compose.oracle.yml`:

```env
LLM_PROVIDER=auto
OPENROUTER_API_KEY=tu_clave_openrouter_aqui
OPENROUTER_MODEL=openrouter/free
GEMINI_API_KEY=tu_clave_gemini_aqui
GEMINI_MODEL=gemini-3.1-flash-lite
```

*(Si más adelante obtienes DeepSeek, basta añadir `DEEPSEEK_API_KEY=...` o cambiar `LLM_PROVIDER=deepseek`.)*

Luego recrea solo el contenedor `backend` (sin levantar contenedores extra ni exceder los 4 GiB RAM):

```bash
docker compose --env-file deploy/.env -f deploy/compose.oracle.yml up -d --build backend
docker compose --env-file deploy/.env -f deploy/compose.oracle.yml exec -T backend \
  env PYTHONPATH=/app python scripts/evaluate_agent.py
```

Al arrancar el contenedor, `ensure_agent_schema_columns()` agregará automáticamente las columnas `context_summary`, `spans_json` y `retries` en PostgreSQL sin pérdida de datos previos.
