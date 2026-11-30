# Guía de exposición final — AeroGuard

## 1. Inicio
1. Doble clic en `INICIAR_AEROGUARD.bat` (raíz del proyecto).
2. Abre `http://127.0.0.1:3000`.
3. Credenciales de demostración: usuario `admin`, contraseña `Admin@12345` (con `@`).
   - Son las únicas credenciales de la app real. `Admin123!` pertenece al modo simulado y no funciona aquí.
   - Solo válidas en la base local de demostración. No usar en producción.
4. API/Swagger: `http://127.0.0.1:8000/docs`.

## 2. Qué es AeroGuard
Prototipo académico de monitoreo civil y análisis administrativo de eventos sintéticos. No ejecuta acciones reales sobre aeronaves ni integra servicios externos durante la demostración.

## 3. Los dos agentes
| | Agente 1 — Centinela | Agente 2 — Comandante |
|---|---|---|
| Clasificación | Reactivo determinista basado en objetivos/reglas | Deliberativo semiautomático asistido por LLM |
| Tarea | Validar telemetría/registros sintéticos, clasificar riesgo y recomendar revisión humana | Consultar herramientas de solo lectura, analizar indicadores y emitir recomendaciones |
| Autonomía | Automática y pausable | Supervisada (HITL); no ejecuta acciones sensibles sin aprobación |
| LLM | No usa tokens | Usa proveedor configurado; si no hay clave, funciona en modo determinista claramente identificado |
| Evidencia | `sentinel_events`, metas, evidencias y latencia | `agent_traces`, herramientas usadas, spans, guardrails y memoria |

## 4. Demostración (5 minutos)
1. **Agente 1:** abrir `#/agent?tab=sentinel`, pulsar el preset **Intrusión crítica >120 m** y luego **Evaluar con Agente 1**.
   - Señalar: datos de entrada, 4 metas, evidencia, decisión y `human_review_required=true`.
2. **Agente 2:** abrir `#/agent?tab=commander`, escribir:
   > Analiza los indicadores de calidad y disponibilidad con los datos disponibles y recomienda mantenimiento. No ejecutes acciones operativas.
   - Señalar: herramientas consultadas, respuesta fundamentada y guardrails.
3. **Conexión:** abrir `#/agent?tab=handoffs`, ejecutar **Probar Flujo Agente 1 -> Agente 2** y mostrar el handoff con datos sintéticos.
4. **Seguridad:** mostrar que el modo es **SUPERVISADO (HITL)** y que el **Kill Switch** está disponible para el administrador.

## 5. Preguntas frecuentes
- **¿Por qué son agentes?** Perciben datos, deciden con reglas/herramientas y actúan dentro de límites; el segundo mantiene memoria, usa herramientas y razona con un LLM o fallback determinista.
- **¿Diferencia con un chatbot?** Ejecutan ciclos de decisión, consultan datos reales de la BD y registran trazas verificables; no solo generan texto.
- **¿Qué pasa si falla el modelo?** La aplicación sigue operando en modo determinista y la interfaz lo indica; no se oculta el fallback.
- **¿LangGraph/RAG/MCP?** LangGraph orquesta el ciclo del Agente 2 (verificado en vivo como `engine=langgraph`); RAG recupera documentación desde Qdrant embebido (`vector_backend=qdrant_embedded`), con NumPy como respaldo; MCP expone herramientas/recursos; LLMOps registra trazas, costo, latencia y evaluación.
- **Limitaciones:** datos sintéticos, sin operación real, sin proveedor LLM de pago (modo determinista declarado), fallbacks NumPy/secuencial disponibles y evaluación académica, no certificación operativa.

## 6. Evidencias
- Capturas: `docs/evidencias_entrega/`.
- Arquitectura: `docs/ARQUITECTURA_AGENTES_IA.md`.
- Estado técnico: `docs/ESTADO_TRABAJO_IA.md`.
- Matriz de requisitos: `docs/MATRIZ_REQUISITOS_AGENTES.md`.
- Pruebas: backend `pytest backend/tests -q` (**220 passed**); frontend `node --test tests/*.test.js` (**24 passed**).
- Análisis estático: Bandit sobre `backend/app` (**0 high, 0 medium, 7 low** documentados).
