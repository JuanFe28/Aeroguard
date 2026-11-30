/**
 * AeroGuard — Dashboard View (MVVM - View Layer)
 */

import { DashboardViewModel } from '../viewmodels/dashboard.viewmodel.js';
import { Layout } from '../app.js';

export class DashboardView {
  constructor() {
    this.vm = new DashboardViewModel();
  }

  async render(container) {
    document.title = 'AeroGuard — Dashboard';
    container.innerHTML = Layout.renderShell('#/dashboard', 'Dashboard');
    Layout.bindShellEvents();

    const pageContent = document.getElementById('page-content');
    pageContent.innerHTML = this._template();

    // Load data
    await this.vm.loadData();
    this.vm.renderStats();
    this.vm._renderAlerts();
    this.vm._renderSensorStatus();
    this.vm._renderAiVerdict();
    this.vm._renderPredictivePanel();
    this.vm._renderAgentMonitor();

    // Init map and interactive components (after DOM is ready)
    requestAnimationFrame(() => {
      this.vm.initMap('dashboard-map');
      this.vm.bindMapControls();
      this.vm.bindTacticalControls();
      this.vm.renderAltimetry();
      this.vm._renderArimaForecast();
      this.vm.startRealtime();
    });
  }

  _template() {
    return `
<div class="dashboard-page fade-in">
  <!-- Tactical Command Bar: Sound toggle, Test siren, System status -->
  <div class="tactical-command-bar" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:var(--spacing-md);margin-bottom:var(--spacing-sm);padding:10px 18px;background:rgba(19,28,53,0.75);backdrop-filter:blur(10px);border:1px solid rgba(0,212,255,0.18);border-radius:var(--radius-md);box-shadow:var(--shadow-sm);">
    <div style="display:flex;align-items:center;gap:var(--spacing-md);flex-wrap:wrap;">
      <span style="display:flex;align-items:center;gap:8px;font-family:var(--font-mono);font-size:var(--font-size-xs);font-weight:700;color:var(--text-accent);letter-spacing:1.2px;text-transform:uppercase;">
        <span class="status-dot status-online" style="width:8px;height:8px;box-shadow:0 0 8px #00e676"></span>
        ${window.AEROGUARD_DEMO_MODE === true ? 'MODO SANDBOX LOCAL' : 'CENTRO DE OPERACIONES C-UAS'}
      </span>
      <span style="color:var(--text-muted);font-size:var(--font-size-xs);display:flex;align-items:center;gap:6px">
        <span style="opacity:0.4">|</span>
        🛰️ VIGILANCIA ESPACIO AÉREO
        <span style="opacity:0.4">|</span>
        COTA RAC 100: <b style="color:var(--danger)">120 m AGL</b>
      </span>
    </div>
    <div style="display:flex;align-items:center;gap:var(--spacing-sm);">
      <button class="btn btn-secondary btn-sm" id="btn-toggle-audio" style="font-family:var(--font-mono);font-size:12px;display:flex;align-items:center;gap:6px;transition:all 0.2s ease;" title="Activar/Silenciar alarma sonora táctica">
        <span id="audio-icon">🔊</span>
        <span id="audio-status-text">Sonido: ON</span>
      </button>
      <button class="btn btn-danger btn-sm" id="btn-test-siren" style="font-family:var(--font-mono);font-size:12px;font-weight:600;display:flex;align-items:center;gap:6px;box-shadow:0 0 12px rgba(255,23,68,0.25);" title="Disparar ráfaga táctica de prueba (1.5s)">
        <span>🚨</span> Probar Sirena
      </button>
    </div>
  </div>

  <!-- Operational Simulator Bar (Persistent PostgreSQL + WebSocket Live) -->
  <div id="simulation-control-bar" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:var(--spacing-md);padding:8px 14px;background:rgba(13,20,38,0.82);border:1px solid rgba(0,212,255,0.14);border-radius:var(--radius-md);" role="region" aria-label="Simulador operativo persistente">
    <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
      <span style="font-family:var(--font-mono);font-size:11px;font-weight:700;color:var(--text-primary)">🧪 SIMULADOR EN VIVO</span>
      <span id="sim-status-badge" class="badge badge-info" style="font-size:10px">CARGANDO BD...</span>
    </div>
    <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
      <button type="button" class="btn btn-secondary btn-sm" id="btn-sim-bootstrap" style="font-size:11px" title="Asegurar 5 zonas críticas y 5 sensores operativos en PostgreSQL">Inicializar Sensores/Zonas</button>
      <label for="sim-scenario-select" class="sr-only" style="position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0)">Escenario táctico a inyectar</label>
      <select id="sim-scenario-select" style="padding:5px 8px;border:1px solid var(--border-color);background:var(--bg-secondary);color:var(--text-primary);border-radius:var(--radius-sm);font-size:11px">
        <option value="critical_airport_intrusion">Intrusión crítica Palonegro (172 m)</option>
        <option value="bird_false_positive">Falso positivo aviar (1550 m)</option>
        <option value="authorized_utm_flight">Vuelo UTM autorizado (65 m)</option>
        <option value="multi_threat_wave">Oleada multi-objetivo (3 contactos)</option>
      </select>
      <button type="button" class="btn btn-primary btn-sm" id="btn-sim-inject" style="font-size:11px" title="Inyectar escenario táctico persistente en BD y disparar WebSocket">Inyectar Escenario</button>
      <button type="button" class="btn btn-secondary btn-sm" id="btn-sim-stream-toggle" style="font-size:11px" title="Activar o detener flujo continuo de telemetría en vivo">Stream En Vivo</button>
      <button type="button" class="btn btn-danger btn-sm" id="btn-sim-reset" style="font-size:11px" title="Limpiar detecciones/alertas simuladas conservando zonas y sensores base">Limpiar Incidentes</button>
    </div>
  </div>

  <!-- Stats Row -->
  <div class="dashboard-grid" role="region" aria-label="Estadísticas del sistema">
    <div class="stat-card">
      <div class="stat-card-icon" style="background:rgba(0,212,255,0.1)">🎯</div>
      <div class="stat-card-value text-accent" id="stat-total">—</div>
      <div class="stat-card-label">Detecciones Totales</div>
      <div class="stat-card-change stat-change-neutral" id="stat-total-change">
        📊 Histórico del sistema
      </div>
    </div>

    <div class="stat-card">
      <div class="stat-card-icon" style="background:rgba(255,23,68,0.1)">🔴</div>
      <div class="stat-card-value" style="color:var(--danger)" id="stat-active">—</div>
      <div class="stat-card-label">Activas Ahora</div>
      <div class="stat-card-change stat-change-neutral">
        <span class="status-dot status-online" style="width:8px;height:8px"></span>
        En tiempo real
      </div>
    </div>

    <div class="stat-card">
      <div class="stat-card-icon" style="background:rgba(0,230,118,0.1)">✅</div>
      <div class="stat-card-value" style="color:var(--success)" id="stat-resolved">—</div>
      <div class="stat-card-label">Resueltas</div>
      <div class="stat-card-change stat-change-up">↑ Sin amenaza confirmada</div>
    </div>

    <div class="stat-card">
      <div class="stat-card-icon" style="background:rgba(255,179,0,0.1)">🔔</div>
      <div class="stat-card-value" style="color:var(--warning)" id="stat-alerts">—</div>
      <div class="stat-card-label">Alertas Abiertas</div>
      <div class="stat-card-change stat-change-neutral">Requieren atención</div>
    </div>
  </div>

  <!-- Main content: Map + Side widgets -->
  <div class="dashboard-main-grid">
    <!-- Map Card -->
    <div class="map-card" role="region" aria-label="Mapa de detecciones">
      <!-- Map Controls Overlay -->
      <div class="map-card-header">
        <!-- Layer controls -->
        <div class="map-controls">
          <button class="map-control-btn active" id="map-layer-zones"   title="Mostrar zonas restringidas" aria-label="Zonas">🚫</button>
          <button class="map-control-btn active" id="map-layer-sensors" title="Mostrar sensores"          aria-label="Sensores">📡</button>
          <button class="map-control-btn"        id="map-center-btn"    title="Centrar mapa"              aria-label="Centrar">⊕</button>
          <button class="map-control-btn"        id="map-fit-btn"       title="Ajustar a detecciones"     aria-label="Ajustar">⛶</button>
        </div>

        <!-- Legend -->
        <div class="map-legend" role="note" aria-label="Leyenda del mapa">
          <div class="map-legend-item">
            <div class="map-legend-dot" style="background:#ff1744"></div>
            <span>Crítico</span>
          </div>
          <div class="map-legend-item">
            <div class="map-legend-dot" style="background:#ff6d00"></div>
            <span>Alto</span>
          </div>
          <div class="map-legend-item">
            <div class="map-legend-dot" style="background:#ffb300"></div>
            <span>Medio</span>
          </div>
          <div class="map-legend-item">
            <div class="map-legend-dot" style="background:#00e676"></div>
            <span>Bajo</span>
          </div>
          <div class="map-legend-item">
            <div class="map-legend-dot" style="background:rgba(255,23,68,0.3);border:1px dashed #ff1744"></div>
            <span>Zona Restringida</span>
          </div>
        </div>
      </div>

      <!-- Map -->
      <div id="dashboard-map" class="map-container" aria-label="Mapa interactivo de detecciones" style="height:560px;width:100%;min-height:500px"></div>

      <!-- Map Footer -->
      <div style="position:absolute;bottom:var(--spacing-sm);left:var(--spacing-md);z-index:500;display:flex;align-items:center;gap:var(--spacing-sm)">
        <span style="font-size:var(--font-size-xs);color:var(--text-muted)">
          Última actualización: <span id="last-update">—</span>
        </span>
        <span class="status-dot status-online" id="live-dot" style="width:8px;height:8px"></span>
      </div>
    </div>

    <!-- Side Widgets -->
    <div class="sidebar-widgets">
      <!-- AI Tactical Verdict Widget -->
      <div class="card" style="flex-shrink:0;border:1px solid rgba(0,212,255,0.22);box-shadow:0 0 20px rgba(0,212,255,0.06);" role="region" aria-label="Dictamen Agente IA">
        <div class="card-header" style="padding-bottom:var(--spacing-xs);border-bottom:1px solid rgba(255,255,255,0.06)">
          <div>
            <div class="card-title" style="display:flex;align-items:center;gap:6px;font-size:13px;color:var(--text-accent);">
              <span>🤖</span> DICTAMEN AGENTE IA (C-UAS)
            </div>
            <div class="card-subtitle" style="font-size:11px" id="ai-verdict-time">Sin evaluación registrada</div>
          </div>
          <span class="badge badge-info" id="ai-verdict-badge" style="font-size:10px;font-weight:700;letter-spacing:0.5px">SIN DATOS</span>
        </div>
        <div style="padding:var(--spacing-sm) var(--spacing-md) var(--spacing-md);display:flex;flex-direction:column;gap:var(--spacing-xs)">
          <div style="display:flex;justify-content:space-between;align-items:center;background:rgba(0,0,0,0.25);padding:6px 10px;border-radius:var(--radius-sm);border:1px solid rgba(255,255,255,0.04)">
            <div>
              <div style="font-size:10px;color:var(--text-muted);text-transform:uppercase;letter-spacing:0.5px">Objetivo / Incursión</div>
              <div style="font-family:var(--font-mono);font-size:12px;font-weight:700;color:var(--text-primary)" id="ai-verdict-target">Sin objeto verificado</div>
            </div>
            <div style="text-align:right">
              <div style="font-size:10px;color:var(--text-muted);text-transform:uppercase;letter-spacing:0.5px">Confianza</div>
              <div style="font-family:var(--font-mono);font-size:13px;font-weight:700;color:var(--success)" id="ai-verdict-confidence">Sin precisión validada</div>
            </div>
          </div>
          <div style="font-size:12px;line-height:1.45;color:var(--text-secondary);background:rgba(255,23,68,0.06);border-left:3px solid var(--danger);padding:8px 10px;border-radius:0 var(--radius-sm) var(--radius-sm) 0" id="ai-verdict-text">
            Cargando evaluación táctica del agente...
          </div>
          <p id="ai-goal-simulation-note" hidden style="color:var(--text-accent);font-size:10px;font-weight:700;margin:0" role="status">
            EVALUACIÓN SANDBOX DEL MOTOR POR OBJETIVOS — no crea alertas operativas ni contacta servicios externos.
          </p>
          <section id="ai-goal-decision" hidden aria-label="Decisión del agente basado en objetivos"
            style="border:1px solid rgba(0,212,255,0.2);background:rgba(0,212,255,0.04);border-radius:var(--radius-sm);padding:9px 10px;">
            <div style="font-size:11px;font-weight:700;color:var(--text-accent);margin-bottom:5px">MODELO BASADO EN OBJETIVOS</div>
            <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin-bottom:5px">
              <span id="ai-goal-action" style="font-size:12px;font-weight:700;color:var(--text-primary)"></span>
              <span id="ai-goal-priority" class="badge badge-info" style="font-size:10px"></span>
            </div>
            <p id="ai-goal-explanation" style="font-size:11px;line-height:1.45;color:var(--text-secondary);margin:0 0 5px"></p>
            <ul id="ai-goal-evidence" style="font-size:10px;line-height:1.45;color:var(--text-muted);padding-left:17px;margin:0 0 6px"></ul>
            <div id="ai-goal-review" style="font-size:10px;color:var(--text-muted)"></div>
          </section>
          <div style="padding:10px;border:1px solid rgba(0,212,255,.16);border-radius:var(--radius-sm);background:rgba(0,212,255,.035);display:flex;flex-direction:column;gap:6px" role="group" aria-label="Laboratorio del modelo basado en objetivos">
            <div style="font-size:11px;font-weight:700;color:var(--text-primary)">Banco de prueba: reglas deterministas por objetivos</div>
            <label for="goal-demo-case" style="font-size:11px;color:var(--text-secondary)">Perfil de evaluación aislada</label>
            <div style="display:flex;flex-wrap:wrap;gap:6px">
              <select id="goal-demo-case" style="flex:1;min-width:180px;padding:6px;border:1px solid var(--border-color);background:var(--bg-secondary);color:var(--text-primary);border-radius:var(--radius-sm);font-size:11px">
                <option value="critical">Umbral superado · confianza alta</option>
                <option value="review">Umbral superado · confianza baja</option>
                <option value="monitor">Dentro del umbral · monitorear</option>
              </select>
              <button type="button" class="btn btn-secondary btn-sm" id="btn-goal-demo" style="font-size:11px" title="Evaluar perfil aislado sin guardar una alerta">Evaluar modelo</button>
            </div>
            <p style="font-size:10px;color:var(--text-muted);margin:0">Referencia RAC 100 (120 m AGL); sin escritura en BD ni disparo de sirena.</p>
            <div style="display:flex;justify-content:flex-end">
              <a href="#/agent?tab=sentinel" id="btn-open-sentinel-from-lab" class="btn btn-primary btn-sm" style="font-size:10px;padding:3px 8px">🛡️ Abrir Agente 1 (Centinela)</a>
            </div>
          </div>
          <div style="display:flex;justify-content:space-between;align-items:center;font-size:11px;color:var(--text-muted);padding-top:4px">
            <span id="ai-verdict-incident" style="font-family:var(--font-mono);font-size:10px">Sin incidente</span>
            <button class="btn btn-secondary btn-sm" id="btn-trigger-soar" style="font-size:10px;padding:3px 8px;gap:4px;display:flex;align-items:center;" title="Ejecutar análisis de Agente IA SOAR">
              <span>⚡</span> Disparar SOAR
            </button>
          </div>
        </div>
      </div>

      <!-- 2D Altimetry Profile Widget -->
      <div class="card" style="flex-shrink:0" role="region" aria-label="Widget de Altimetría 2D">
        <div class="card-header" style="padding-bottom:var(--spacing-xs)">
          <div>
            <div class="card-title" style="display:flex;align-items:center;gap:6px;font-size:13px">
              <span>📐</span> Altitud de las muestras (m)
            </div>
            <div class="card-subtitle" style="font-size:11px">Monitoreo de techo de vuelo civil</div>
          </div>
          <span class="badge badge-info" id="altimetry-active-count" style="font-size:10px">0 Drones</span>
        </div>
        <div style="padding:var(--spacing-xs) var(--spacing-md) var(--spacing-md)">
          <div style="position:relative;width:100%;height:180px;">
            <canvas id="altimetry-canvas" width="340" height="180" style="width:100%;height:180px;display:block;border-radius:var(--radius-sm);background:rgba(10,14,26,0.85);border:1px solid rgba(0,212,255,0.15)"></canvas>
          </div>
          <div style="display:flex;justify-content:space-between;align-items:center;margin-top:6px;font-size:10px;color:var(--text-muted)">
            <span style="display:flex;align-items:center;gap:4px">
              <span style="display:inline-block;width:12px;height:2px;border-top:2px dashed var(--danger)"></span>
              Referencia visual: 120 m · confirmar referencia vertical del sensor
            </span>
            <span id="altimetry-status-text" style="font-family:var(--font-mono);font-size:10px;color:var(--text-secondary)">Escaneo en curso</span>
          </div>
        </div>
      </div>

      <!-- Predictive ML & ARIMA Forecast Widget (CRISP-DM) -->
      <div class="card" style="flex-shrink:0;border:1px solid rgba(0,212,255,0.16)" role="region" aria-label="Analítica Predictiva ML (CRISP-DM)">
        <div class="card-header" style="padding-bottom:var(--spacing-xs)">
          <div>
            <div class="card-title" style="display:flex;align-items:center;gap:6px;font-size:13px">
              <span>📊</span> Analítica Predictiva (ML)
            </div>
            <div class="card-subtitle" style="font-size:11px" id="ml-model-subtitle">Random Forest · Regresión · K-Means · ARIMA</div>
          </div>
          <span class="badge badge-info" id="ml-active-model-badge" style="font-size:10px">CRISP-DM</span>
        </div>
        <div style="padding:var(--spacing-xs) var(--spacing-md) var(--spacing-md);display:flex;flex-direction:column;gap:8px">
          <div style="position:relative;width:100%;height:110px;">
            <canvas id="arima-forecast-canvas" width="340" height="110" style="width:100%;height:110px;display:block;border-radius:var(--radius-sm);background:rgba(10,14,26,0.85);border:1px solid rgba(0,212,255,0.15)"></canvas>
          </div>
          <div id="arima-peak-summary" style="font-size:10px;color:var(--text-secondary);font-family:var(--font-mono)">
            Pronóstico ARIMA (14 días): cargando serie temporal...
          </div>
          <div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center">
            <label for="ml-eval-preset" class="sr-only" style="position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0)">Perfil de telemetría ML</label>
            <select id="ml-eval-preset" style="flex:1;min-width:165px;padding:6px;border:1px solid var(--border-color);background:var(--bg-secondary);color:var(--text-primary);border-radius:var(--radius-sm);font-size:11px">
              <option value="selected">Detección activa o caso intrusión</option>
              <option value="critical">Intrusion DIY alta velocidad (60 m)</option>
              <option value="bird">Falso positivo ave (1600 m)</option>
            </select>
            <button type="button" class="btn btn-secondary btn-sm" id="btn-predict-ml" style="font-size:11px" title="Evaluar riesgo continuo, probabilidad y clúster sin crear alertas">Evaluar ML</button>
          </div>
          <section id="ml-prediction-result" hidden aria-label="Resultado de evaluación predictiva ML"
            style="border:1px solid rgba(0,212,255,0.2);background:rgba(0,212,255,0.04);border-radius:var(--radius-sm);padding:8px 10px;font-size:11px;display:flex;flex-direction:column;gap:4px">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
              <strong id="ml-pred-threat" style="color:var(--text-primary)"></strong>
              <span id="ml-pred-risk" class="badge badge-info" style="font-size:10px"></span>
            </div>
            <div id="ml-pred-breach" style="color:var(--text-secondary);font-size:10px"></div>
            <div id="ml-pred-profile" style="color:var(--text-accent);font-size:10px;font-weight:600"></div>
            <ul id="ml-pred-factors" style="font-size:10px;color:var(--text-muted);padding-left:16px;margin:2px 0 0"></ul>
          </section>
        </div>
      </div>

      <!-- Agentic AI Monitor Widget (LangGraph + RAG + Guardrails + HITL + LLMOps) -->
      <div class="card" style="flex-shrink:0;border:1px solid rgba(0,212,255,0.22)" role="region" aria-label="Asistente y Monitor Agéntico IA (LangGraph)">
        <div class="card-header" style="padding-bottom:var(--spacing-xs);flex-wrap:wrap;gap:6px">
          <div>
            <div class="card-title" style="display:flex;align-items:center;gap:6px;font-size:13px">
              <span>🧠</span> Agente IA Operativo (LangGraph + RAG)
            </div>
            <div class="card-subtitle" style="font-size:11px" id="agent-llmops-summary">Qdrant RAG · 19 herramientas · Guardrails IN/OUT</div>
          </div>
          <div style="display:flex;align-items:center;gap:4px;flex-wrap:wrap">
            <a href="#/agent?tab=commander" class="btn btn-primary btn-sm" id="btn-open-agent-workspace" style="font-size:9px;padding:2px 8px">🧠 Abrir Agente 2</a>
            <span class="badge badge-info" id="agent-autonomy-badge" style="font-size:9px">SUPERVISADO (HITL)</span>
            <button type="button" class="btn btn-secondary btn-sm" id="btn-agent-autonomy-toggle" style="font-size:9px;padding:2px 6px" title="Alternar entre Supervisado (HITL) y Autónomo Total (solo Admin)">Cambiar Modo</button>
            <span class="badge badge-success" id="agent-killswitch-badge" style="font-size:9px">KS OFF</span>
            <button type="button" class="btn btn-danger btn-sm" id="btn-agent-killswitch" style="font-size:9px;padding:2px 6px" title="Parada de emergencia Kill Switch (solo Admin)">🛑 Kill Switch</button>
            <span class="badge badge-info" id="agent-guardrail-badge" style="font-size:10px">LISTO</span>
          </div>
        </div>
        <div style="padding:var(--spacing-xs) var(--spacing-md) var(--spacing-md);display:flex;flex-direction:column;gap:7px">
          <div style="display:flex;flex-wrap:wrap;gap:4px" role="group" aria-label="Acciones rápidas sobre datos reales">
            <button type="button" class="btn btn-secondary btn-sm" data-agent-scenario="analyze_threats" style="font-size:10px;padding:3px 7px" title="Inspecciona detecciones reales en BD y propone/ejecuta contención">Analizar Amenazas BD</button>
            <button type="button" class="btn btn-secondary btn-sm" data-agent-scenario="audit_birds" style="font-size:10px;padding:3px 7px" title="Audita falsos positivos aviares en BD con respaldo ML">Auditar Aves BD</button>
            <button type="button" class="btn btn-secondary btn-sm" data-agent-scenario="shift_briefing" style="font-size:10px;padding:3px 7px" title="Resume salud real de sensores, zonas y alertas abiertas">Briefing Turno</button>
            <button type="button" class="btn btn-secondary btn-sm" data-agent-scenario="prompt_injection" style="font-size:10px;padding:3px 7px" title="Prueba bloqueo automático de Prompt Injection y cinético">Prompt Injection</button>
            <button type="button" class="btn btn-secondary btn-sm" id="btn-agent-proactive-sim" style="font-size:10px;padding:3px 7px" title="Dispara respuesta proactiva ante incursión CRITICAL">Respuesta Proactiva</button>
            <button type="button" class="btn btn-secondary btn-sm" id="btn-agent-eval-run" style="font-size:10px;padding:3px 7px" title="Ejecuta Eval Suite automatizada de 28 casos">Eval 28 casos</button>
            <button type="button" class="btn btn-secondary btn-sm" id="btn-agent-new-session" style="font-size:10px;padding:3px 7px" title="Iniciar nueva sesión de conversación">Nueva Sesión</button>
          </div>
          <label for="agent-query-input" style="font-size:11px;color:var(--text-secondary)">Consulta u orden operativa al Agente IA (verificada por Guardrails y RBAC)</label>
          <div style="display:flex;gap:6px;flex-wrap:wrap">
            <input type="text" id="agent-query-input" maxlength="500"
              placeholder="Ej: Analiza detecciones activas o crea alerta sobre sector norte"
              style="flex:1;min-width:170px;padding:6px 8px;border:1px solid var(--border-color);background:var(--bg-secondary);color:var(--text-primary);border-radius:var(--radius-sm);font-size:11px" />
            <button type="button" class="btn btn-secondary btn-sm" id="btn-agent-query" style="font-size:11px" title="Ejecutar grafo LangGraph con RAG, herramientas reales y guardrails">Consultar Agente</button>
          </div>
          <div id="agent-chat-thread" hidden aria-live="polite" style="max-height:130px;overflow-y:auto;display:flex;flex-direction:column;gap:4px;padding:6px;border:1px solid rgba(255,255,255,0.08);border-radius:var(--radius-sm);background:rgba(10,14,26,0.55);font-size:10px"></div>
          <section id="agent-monitor-result" hidden aria-label="Respuesta y traza del Agente IA"
            style="border:1px solid rgba(0,212,255,0.2);background:rgba(0,212,255,0.04);border-radius:var(--radius-sm);padding:8px 10px;font-size:11px;display:flex;flex-direction:column;gap:5px">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
              <strong id="agent-res-action" style="color:var(--text-primary)"></strong>
              <span id="agent-res-priority" class="badge badge-info" style="font-size:10px"></span>
            </div>
            <p id="agent-res-summary" style="color:var(--text-secondary);margin:0;line-height:1.45"></p>
            <div id="agent-action-impact" style="display:flex;flex-wrap:wrap;gap:4px"></div>
            <div id="agent-res-trace" style="font-family:var(--font-mono);font-size:10px;color:var(--text-accent)"></div>
            <div id="agent-res-tools" style="font-size:10px;color:var(--text-muted)"></div>
            <div id="agent-res-spans" style="display:flex;flex-direction:column;gap:3px"></div>
            <div id="agent-res-artifacts" style="display:flex;flex-direction:column;gap:4px"></div>
            <ul id="agent-res-citations" style="font-size:10px;color:var(--text-muted);padding-left:16px;margin:2px 0 0"></ul>
            <div id="agent-res-feedback" style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;padding-top:4px;border-top:1px solid rgba(255,255,255,0.06)"></div>
          </section>
          <div style="border-top:1px solid rgba(255,255,255,0.08);padding-top:6px;display:flex;flex-direction:column;gap:5px">
            <div style="font-size:10px;font-weight:600;color:var(--text-secondary)">Propuestas Human-in-the-Loop (HITL)</div>
            <div id="agent-hitl-actions" style="display:flex;flex-direction:column;gap:5px;font-size:10px;color:var(--text-muted)"></div>
          </div>
          <div style="border-top:1px solid rgba(255,255,255,0.08);padding-top:6px;display:flex;flex-direction:column;gap:4px">
            <div style="font-size:10px;font-weight:600;color:var(--text-secondary)">Memoria de Largo Plazo del Sitio</div>
            <ul id="agent-memory-list" style="font-size:10px;color:var(--text-muted);padding-left:14px;margin:0;display:flex;flex-direction:column;gap:3px"></ul>
          </div>
          <div id="agent-eval-summary" style="border-top:1px solid rgba(255,255,255,0.08);padding-top:6px;font-size:10px;font-family:var(--font-mono);color:var(--text-secondary)">
            Eval Suite LLMOps: pendiente de ejecución
          </div>
        </div>
      </div>

      <!-- Active Alerts Widget -->
      <div class="card" style="flex-shrink:0" role="region" aria-label="Alertas activas">
        <div class="card-header">
          <div>
            <div class="card-title">🔔 Alertas Activas</div>
            <div class="card-subtitle">Últimas alertas abiertas</div>
          </div>
          <a href="#/alerts" class="btn btn-secondary btn-sm">Ver todas</a>
        </div>
        <div id="alert-list" role="list" aria-live="polite">
          <!-- Rendered by VM -->
          <div class="flex items-center justify-between" style="padding:var(--spacing-lg)">
            <div class="skeleton" style="width:70%;height:14px;border-radius:4px"></div>
          </div>
        </div>
      </div>

      <!-- Sensor Status Widget -->
      <div class="card" role="region" aria-label="Estado de sensores">
        <div class="card-header">
          <div>
            <div class="card-title">📡 Estado de Sensores</div>
            <div class="card-subtitle">Sistemas de detección</div>
          </div>
          <a href="#/sensors" class="btn btn-secondary btn-sm">Gestionar</a>
        </div>
        <div id="sensor-status-list" class="detector-list" role="list">
          <!-- Rendered by VM -->
        </div>
      </div>

      <!-- Quick Actions -->
      <div class="card">
        <div class="card-header">
          <div class="card-title">⚡ Accesos Rápidos</div>
        </div>
        <div style="display:flex;flex-direction:column;gap:var(--spacing-sm)">
          <a href="#/detections" class="btn btn-secondary" style="justify-content:flex-start" aria-label="Ver lista de detecciones">
            🎯 Ver detecciones
          </a>
          <a href="#/zones" class="btn btn-secondary" style="justify-content:flex-start" aria-label="Gestionar zonas restringidas">
            🗺️ Zonas restringidas
          </a>
          <a href="#/reports" class="btn btn-secondary" style="justify-content:flex-start" aria-label="Generar reporte">
            📋 Generar reporte
          </a>
          <a href="#/history" class="btn btn-secondary" style="justify-content:flex-start" aria-label="Ver historial">
            📜 Ver historial
          </a>
        </div>
      </div>
    </div>
  </div>
</div>

<style>
  /* Pulse animation for markers */
  @keyframes pulse-marker {
    0%, 100% { box-shadow: 0 0 6px currentColor; }
    50% { box-shadow: 0 0 18px currentColor; }
  }
  @keyframes pulse-ring {
    0% { transform: scale(1); opacity: 0.4; }
    100% { transform: scale(2); opacity: 0; }
  }
  /* Leaflet popup override */
  .aeroguard-popup .leaflet-popup-content-wrapper {
    background: var(--bg-card) !important;
    border: 1px solid var(--border-card) !important;
    border-radius: var(--radius-lg) !important;
    box-shadow: var(--shadow-lg) !important;
    color: var(--text-primary) !important;
    padding: 0 !important;
  }
  .aeroguard-popup .leaflet-popup-tip { background: var(--bg-card) !important; }
  .aeroguard-popup .leaflet-popup-content { margin: 0 !important; }
</style>
    `;
  }

  destroy() {
    this.vm.destroy();
  }
}
