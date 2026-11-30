# Estado de trabajo — integración final AeroGuard

Actualizado: 2026-11-30

## Base de trabajo
- Rama de entrega: `release/aeroguard-entrega-final`
- Base: `origin/feat/juan` @ `27803c0` (fast-forward desde `feat/alvino` @ `e0eb25c`; 0 commits detrás, 13 delante).
- Respaldo de archivos locales no rastreados: `C:\Users\camac\AppData\Local\Temp\opencode\aeroguard-backup\untracked-backup.zip` (docs/presentacion, imágenes).
- No se han eliminado archivos locales ni bases de datos.

## Estado del entorno
- Python: `.venv\Scripts\python.exe` (3.12.14). Node v24.15.0, npm 11.12.1.
- `.env` local: SQLite `./tmp/expo/aeroguard.db`, `DEBUG=true`, sin claves LLM en el archivo.
- `LLM_PROVIDER` por defecto: `deterministic` (sin coste). No se ha confirmado ninguna clave gratuita de proveedor externo.
- Backend esperado: http://127.0.0.1:8000 — Frontend: http://127.0.0.1:3000

## Arquitectura existente (no reconstruida)
- Agente 1 Centinela: `sentinel_agent_service.py`, reactivo/basado en objetivos, determinista.
- Agente 2 Comandante: `agent_graph_service.py` (LangGraph, herramientas, RAG, memoria, guardrails, LLMOps).
- Endpoints multiagente en `backend/app/api/v1/endpoints/agent.py`; UI `#/agent` con pestañas sentinel/commander/handoffs.
- Handoff y demo flow con datos sintéticos.

## Cierre 2026-11-30
- Suite backend final: **220 passed** (corregida la poda RAG en backend NumPy).
- Suite frontend final: **24 passed** con `node --test tests/*.test.js`; captura Selenium/Edge sin errores de consola JS.
- Runtime verificado: `engine=langgraph` y `vector_backend=qdrant_embedded` con `qdrant-client 1.15.1` y `langgraph 1.2.24`. Los fallbacks NumPy/secuencial siguen disponibles y probados.
- UI: guia rapida de 3 pasos, etiquetas de navegacion completas (sidebar 292 px) y textos de latencia sin afirmaciones no verificadas.
- Inicio reproducible: `INICIAR_AEROGUARD.bat` (reutiliza `.venv` y `scripts/expo_local.py`).
- Proveedor LLM real: no configurado; modo `deterministic` verificado. Ollama local disponible para pruebas, no usado en la demo por latencia/calidad.
- Seguridad: Bandit sobre `backend/app` con **0 high / 0 medium / 7 low** (falsos positivos documentados en `docs/MATRIZ_REQUISITOS_AGENTES.md`); sin claves en Git; acciones sensibles bajo HITL/Kill Switch; demo con datos sinteticos.
- Documentos de entrega: `docs/GUIA_EXPOSICION_FINAL.md`, `docs/MATRIZ_REQUISITOS_AGENTES.md`, `docs/ARQUITECTURA_AGENTES_IA.md` y capturas en `docs/evidencias_entrega/`.

