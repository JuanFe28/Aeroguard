/**
 * AeroGuard — Centro Agéntico IA Dedicado (#/agent)
 */

import { Layout } from '../app.js';
import { AgentWorkspaceViewModel } from '../viewmodels/agent.viewmodel.js';

export class AgentView {
  constructor() {
    this.vm = new AgentWorkspaceViewModel();
  }

  async render(container, query = {}) {
    document.title = 'AeroGuard — Agentes IA';
    const tabParam = query?.tab ? `?tab=${query.tab}` : '';
    container.innerHTML = Layout.renderShell(`#/agent${tabParam}`, 'Agentes IA');
    Layout.bindShellEvents();

    const pageContent = document.getElementById('page-content');
    pageContent.innerHTML = this._template();

    this.vm.applyRouteQuery?.(query);
    await this.vm.loadAll();
    this.vm.bindEvents();
    this.vm.renderAll();

    requestAnimationFrame(() => {
      this.vm.initMap('agent-ws-map');
      this.vm.startRealtime();
    });
  }

  _template() {
    return `
<div class="agent-workspace fade-in">
  <!-- Barra superior limpia de control -->
  <div class="agent-ws-header">
    <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
      <span class="badge badge-info" id="agent-ws-autonomy-badge" style="font-size:11px">SUPERVISADO (HITL)</span>
      <button type="button" class="btn btn-secondary btn-sm" id="btn-agent-ws-autonomy-toggle">Activar Autónomo Total</button>
      <span class="badge badge-success" id="agent-ws-killswitch-badge" style="font-size:11px">KILL SWITCH OFF</span>
      <button type="button" class="btn btn-danger btn-sm" id="btn-agent-ws-killswitch" title="Parada de emergencia para congelar acciones autónomas y escrituras (solo Administrador)">🛑 Kill Switch</button>
      <span id="agent-ws-llmops" style="font-size:11px;color:var(--text-muted);font-family:var(--font-mono)">
        19 herramientas · listo
      </span>
    </div>
    <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
      <label for="agent-ws-session-select" class="sr-only" style="position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0)">Sesión agéntica</label>
      <select id="agent-ws-session-select" class="form-select" style="width:200px;font-size:11px"></select>
      <button type="button" class="btn btn-primary btn-sm" id="btn-agent-ws-new-session">+ Nueva</button>
    </div>
  </div>

  <div id="agent-ws-killswitch-banner" class="agent-killswitch-banner" role="alert" hidden></div>

  <!-- Selector visual limpio de 2 agentes -->
  <section id="agent-team-header" class="agent-team-grid" aria-label="Selecciona un agente inteligente">
    <div id="agent-team-card-sentinel" class="agent-team-card sentinel" role="button" tabindex="0">
      <div class="agent-team-card-top">
        <div>
          <strong style="font-size:14px;color:var(--text-primary)">🛡️ Agente 1 · Centinela</strong>
          <div style="font-size:11px;color:var(--text-muted)">Filtro automático y reactivo (sin IA, 0 tokens)</div>
        </div>
        <span class="badge badge-success" id="sentinel-status-badge" style="font-size:10px">ONLINE · AUTO</span>
      </div>
      <p class="agent-team-desc">Revisa cada alerta en milisegundos. Descarta aves y vuelos seguros por su cuenta; si hay peligro real, le pasa el caso al Comandante.</p>
      <div class="agent-team-card-foot">
        <span id="sentinel-card-metrics" style="font-size:11px;color:var(--text-muted)">0 evaluados · 0 ruido filtrado · 0 escalados</span>
        <button type="button" class="btn btn-secondary btn-sm" id="btn-open-agent-sentinel">Usar Centinela</button>
      </div>
    </div>

    <div id="agent-team-card-commander" class="agent-team-card commander active-agent" role="button" tabindex="0">
      <div class="agent-team-card-top">
        <div>
          <strong style="font-size:14px;color:var(--text-primary)">🧠 Agente 2 · Comandante</strong>
          <div style="font-size:11px;color:var(--text-muted)">Asistente IA deliberativo (chat, mapa, PDF y aprobaciones)</div>
        </div>
        <span class="badge badge-info" id="commander-status-badge" style="font-size:10px">SUPERVISADO HITL</span>
      </div>
      <p class="agent-team-desc">Responde tus preguntas en español, consulta datos reales en el sistema, crea reportes PDF y propone geocercas esperando tu aprobación.</p>
      <div class="agent-team-card-foot">
        <span id="commander-card-metrics" style="font-size:11px;color:var(--text-muted)">0 trazas · 0 pendientes</span>
        <button type="button" class="btn btn-primary btn-sm" id="btn-open-agent-commander">Usar Comandante</button>
      </div>
    </div>
  </section>

  <!-- Sub-barra única: pestañas del workspace + pruebas guiadas de 1 clic -->
  <div class="agent-ws-mode-bar">
    <div class="agent-ws-mode-tabs" role="tablist" aria-label="Elegir vista de agente">
      <button type="button" class="agent-ws-mode-btn active" id="tab-btn-workspace-commander" data-workspace-view="commander" role="tab">🧠 Agente 2: Comandante</button>
      <button type="button" class="agent-ws-mode-btn" id="tab-btn-workspace-sentinel" data-workspace-view="sentinel" role="tab">🛡️ Agente 1: Centinela</button>
      <button type="button" class="agent-ws-mode-btn" id="tab-btn-workspace-handoffs" data-workspace-view="handoffs" role="tab">🔗 Cómo trabajan juntos</button>
    </div>
    <div class="agent-ws-quick-demos">
      <span id="team-handoff-counters" style="font-size:11px;color:var(--text-muted)">0 escalados · 0 consultas inversas</span>
      <button type="button" class="btn btn-secondary btn-sm" id="btn-demo-sentinel-bird" title="Simula un ave para ver cómo el Agente 1 la descarta sin molestarte">🐦 Probar filtro (Ave)</button>
      <button type="button" class="btn btn-primary btn-sm" id="btn-demo-team-handoff" title="Simula un dron peligroso para ver cómo el Agente 1 avisa al Agente 2">🚨 Probar paso 1 → 2</button>
    </div>
  </div>

  <!-- VISTA 1: Agente 2 · Comandante (Chat claro + Mapa/Aprobaciones) -->
  <div id="agent-view-commander" class="agent-workspace-pane">
    <div class="agent-ws-grid">
      <!-- Columna Izquierda: Conversación -->
      <section class="agent-chat-panel" aria-label="Conversación con el Agente 2 Comandante">
        <div class="agent-howto-inline">
          Escribe tu pregunta o elige un botón rápido. En modo <strong>Supervisado</strong> el agente siempre pide tu permiso antes de cambiar el mapa o alertas.
        </div>
        <div class="agent-quick-strip">
          <button type="button" class="btn btn-secondary btn-sm" data-ws-prompt="analyze_real" style="font-size:11px">🔍 ¿Hay peligro ahora?</button>
          <button type="button" class="btn btn-secondary btn-sm" data-ws-prompt="sim_and_contain" style="font-size:11px">🚨 Simular intrusión y contener</button>
          <button type="button" class="btn btn-secondary btn-sm" data-ws-prompt="gen_pdf" style="font-size:11px">📄 Crear reporte PDF</button>
          <button type="button" class="btn btn-secondary btn-sm" data-ws-prompt="sec_test" style="font-size:11px">🛡️ Probar bloqueo</button>
        </div>

        <div id="agent-ws-messages" class="agent-chat-messages" aria-live="polite"></div>

        <div class="agent-composer">
          <label for="agent-ws-input" class="sr-only" style="position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0)">Orden directa al Agente IA</label>
          <textarea id="agent-ws-input" class="form-input" rows="2" maxlength="1000"
            placeholder="Ej: ¿Hay algún dron peligroso ahora? o Crea una geocerca sobre la alerta crítica..."></textarea>
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
            <span style="font-size:11px;color:var(--text-muted)">Enter para enviar · Shift+Enter para salto de línea</span>
            <button type="button" class="btn btn-primary btn-sm" id="btn-agent-ws-send">Enviar al Agente</button>
          </div>
        </div>
      </section>

      <!-- Columna Derecha: Mapa, Aprobaciones, Memoria y Avanzado -->
      <aside class="agent-live-panel" aria-label="Panel operativo del Agente 2">
        <div class="agent-live-tabs" role="tablist">
          <button type="button" class="agent-tab-btn active" data-agent-tab="map" role="tab">🗺️ Mapa</button>
          <button type="button" class="agent-tab-btn" id="agent-ws-tab-btn-actions" data-agent-tab="actions" role="tab">⚡ Aprobaciones</button>
          <button type="button" class="agent-tab-btn" data-agent-tab="memory" role="tab">🧠 Memoria</button>
          <button type="button" class="agent-tab-btn" data-agent-tab="llmops" role="tab">⚙️ Avanzado</button>
        </div>

        <div class="agent-live-body">
          <div id="agent-ws-tab-map" class="agent-tab-pane">
            <div id="agent-ws-kpi-grid" class="agent-kpi-grid"></div>
            <div style="position:relative">
              <div style="position:absolute;top:8px;right:8px;z-index:500;display:flex;gap:4px;background:rgba(10,14,26,0.85);padding:4px 6px;border-radius:6px;border:1px solid rgba(255,255,255,0.12)">
                <button type="button" id="btn-ws-jump-buca" class="btn btn-secondary btn-sm" style="font-size:10px;padding:2px 6px">Bucaramanga</button>
                <button type="button" id="btn-ws-jump-bogota" class="btn btn-secondary btn-sm" style="font-size:10px;padding:2px 6px">Bogotá</button>
                <button type="button" id="btn-ws-fit-all" class="btn btn-secondary btn-sm" style="font-size:10px;padding:2px 6px">Todo</button>
              </div>
              <div id="agent-ws-map" class="agent-ws-map-box"></div>
            </div>

            <details class="agent-advanced-details">
              <summary>🧪 Simulador manual de escenarios</summary>
              <div class="agent-live-card" style="gap:6px;margin-top:8px" role="region" aria-label="Simulador táctico rápido">
                <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap">
                  <strong style="font-size:11px;color:var(--text-primary)">Inyectar detección de prueba</strong>
                  <span class="badge badge-info" id="agent-ws-sim-badge" style="font-size:10px">Cargando...</span>
                </div>
                <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">
                  <label for="agent-ws-sim-select" class="sr-only" style="position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0)">Escenario</label>
                  <select id="agent-ws-sim-select" class="form-select" style="flex:1;min-width:160px;font-size:11px">
                    <option value="critical_airport_intrusion">Intrusión Palonegro (172 m)</option>
                    <option value="bird_false_positive">Falso positivo aviar (42 m)</option>
                    <option value="authorized_utm_flight">Vuelo UTM autorizado (95 m)</option>
                    <option value="multi_threat_wave">Oleada multi-amenaza (3)</option>
                  </select>
                  <button type="button" class="btn btn-primary btn-sm" id="btn-agent-ws-sim-inject">Inyectar</button>
                  <button type="button" class="btn btn-secondary btn-sm" id="btn-agent-ws-stream-toggle">Stream En Vivo</button>
                  <button type="button" class="btn btn-danger btn-sm" id="btn-agent-ws-sim-reset">Limpiar</button>
                </div>
              </div>
            </details>

            <div id="agent-ws-live-state" class="agent-live-list"></div>
          </div>

          <div id="agent-ws-tab-actions" class="agent-tab-pane" hidden>
            <div id="agent-ws-actions-list" class="agent-live-list"></div>
          </div>

          <div id="agent-ws-tab-memory" class="agent-tab-pane" hidden>
            <div class="agent-live-card" style="gap:6px">
              <strong style="font-size:12px">Guardar regla o dato del sitio para que el agente lo recuerde</strong>
              <input type="text" id="agent-ws-mem-key" class="form-input" placeholder="Nombre corto (ej: dron_utm_norte)" />
              <input type="text" id="agent-ws-mem-content" class="form-input" placeholder="Descripción clara que el agente deba recordar..." />
              <select id="agent-ws-mem-category" class="form-select">
                <option value="site_fact">Hecho del sitio</option>
                <option value="authorized_exception">Excepción autorizada</option>
                <option value="operator_preference">Preferencia operador</option>
              </select>
              <button type="button" class="btn btn-primary btn-sm" id="btn-agent-ws-mem-save">Guardar en Memoria</button>
            </div>
            <div id="agent-ws-mem-list" class="agent-live-list"></div>
          </div>

          <div id="agent-ws-tab-llmops" class="agent-tab-pane" hidden>
            <div id="agent-ws-llmops-kpis" class="agent-llmops-kpis"></div>
            <div class="agent-live-card" style="gap:6px">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap">
                <div id="agent-ws-eval-box" style="font-family:var(--font-mono);font-size:11px">Eval Suite (28 casos)</div>
                <button type="button" class="btn btn-primary btn-sm" id="btn-agent-ws-eval-run">Ejecutar Eval 28 casos</button>
              </div>
              <button type="button" class="btn btn-secondary btn-sm" id="btn-agent-ws-proactive">⚡ Disparar Respuesta Proactiva CRITICAL</button>
            </div>
            <div id="agent-ws-eval-history" class="agent-live-list"></div>
            <div id="agent-ws-mcp-list" class="agent-live-list"></div>
          </div>
        </div>
      </aside>
    </div>
  </div>

  <!-- VISTA 2: Agente 1 · Centinela (Flujo guiado en 2 pasos) -->
  <div id="agent-view-sentinel" class="agent-workspace-pane" hidden>
    <div class="agent-sentinel-layout">
      <section class="agent-sentinel-card" aria-label="Evaluador sencillo del Agente 1 Centinela">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
          <strong style="font-size:14px">🛡️ Agente 1 · Centinela (Filtro rápido)</strong>
          <span class="badge badge-success" style="font-size:10px">Automático · 0 tokens</span>
        </div>

        <div class="agent-howto-box">
          <strong>¿Cómo funciona?</strong> Elige un caso de prueba abajo y pulsa <strong>Evaluar</strong>. Si es un ave o vuelo seguro, Centinela lo filtra solo; si supera 120 m o hay peligro, avisa al Agente 2 automáticamente.
        </div>

        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button type="button" class="btn btn-secondary btn-sm active" data-sentinel-preset="bird">🐦 Ave inofensiva (descarta)</button>
          <button type="button" class="btn btn-secondary btn-sm" data-sentinel-preset="normal">✈️ Vuelo seguro (monitorea)</button>
          <button type="button" class="btn btn-danger btn-sm" data-sentinel-preset="critical">🚨 Intrusión &gt;120 m (escala)</button>
        </div>

        <div id="sentinel-preset-summary" class="agent-preset-summary">Caso listo: Ave inofensiva (42 m, lejos de zona) → se espera descarte automático sin alarmas.</div>

        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
          <button type="button" class="btn btn-primary" id="btn-sentinel-evaluate">🛡️ Evaluar ahora con Centinela</button>
          <button type="button" class="btn btn-secondary btn-sm" id="btn-sentinel-auto-toggle">Pausar Auto</button>
        </div>

        <details class="agent-advanced-details">
          <summary>⚙️ Ajustar datos técnicos o elegir una detección real de la BD</summary>
          <div style="display:flex;flex-direction:column;gap:8px;margin-top:8px">
            <div style="display:flex;flex-direction:column;gap:4px">
              <label for="sentinel-detection-select" style="font-size:11px;color:var(--text-secondary)">Seleccionar detección real activa en BD:</label>
              <select id="sentinel-detection-select" class="form-select" style="font-size:11px">
                <option value="">Usar caso de prueba / telemetría abajo</option>
              </select>
            </div>
            <div style="display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px">
              <div>
                <label for="sentinel-drone-id" style="font-size:10px;color:var(--text-muted)">ID Contacto</label>
                <input type="text" id="sentinel-drone-id" class="form-input" value="BIO-AVE-01" />
              </div>
              <div>
                <label for="sentinel-altitude" style="font-size:10px;color:var(--text-muted)">Altitud AGL (m)</label>
                <input type="number" id="sentinel-altitude" class="form-input" value="42" min="0" max="1500" />
              </div>
              <div>
                <label for="sentinel-speed" style="font-size:10px;color:var(--text-muted)">Velocidad (m/s)</label>
                <input type="number" id="sentinel-speed" class="form-input" value="5" min="0" max="100" step="0.5" />
              </div>
              <div>
                <label for="sentinel-distance" style="font-size:10px;color:var(--text-muted)">Distancia geocerca (m)</label>
                <input type="number" id="sentinel-distance" class="form-input" value="320" min="0" max="25000" />
              </div>
              <div>
                <label for="sentinel-class" style="font-size:10px;color:var(--text-muted)">Clase</label>
                <select id="sentinel-class" class="form-select">
                  <option value="bird_false_pos">bird_false_pos (Ave)</option>
                  <option value="quadcopter">quadcopter</option>
                  <option value="fixed_wing">fixed_wing</option>
                  <option value="hexacopter">hexacopter</option>
                  <option value="diy_custom">diy_custom</option>
                </select>
              </div>
              <div>
                <label for="sentinel-pattern" style="font-size:10px;color:var(--text-muted)">Patrón de vuelo</label>
                <select id="sentinel-pattern" class="form-select">
                  <option value="Erratico">Erratico</option>
                  <option value="Patrullaje">Patrullaje</option>
                  <option value="Directo">Directo</option>
                  <option value="Estacionario">Estacionario</option>
                  <option value="Evasivo">Evasivo</option>
                </select>
              </div>
              <div>
                <label for="sentinel-confidence" style="font-size:10px;color:var(--text-muted)">Confianza IA (0-1)</label>
                <input type="number" id="sentinel-confidence" class="form-input" value="0.45" min="0" max="1" step="0.01" />
              </div>
              <label style="display:flex;align-items:center;gap:6px;font-size:11px;color:var(--text-secondary);padding-top:16px">
                <input type="checkbox" id="sentinel-trigger-handoff" checked />
                Pasar al Agente 2 si hay peligro
              </label>
            </div>
          </div>
        </details>

        <div id="sentinel-eval-result" class="agent-live-list"></div>
      </section>

      <section class="agent-sentinel-card" aria-label="Decisiones recientes del Agente 1">
        <strong style="font-size:13px">📋 Decisiones recientes de Centinela</strong>
        <div id="sentinel-events-list" class="agent-live-list"></div>
      </section>
    </div>
  </div>

  <!-- VISTA 3: Conexión Agente 1 <-> Agente 2 -->
  <div id="agent-view-handoffs" class="agent-workspace-pane" hidden>
    <div class="agent-sentinel-card">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
        <strong style="font-size:14px">🔗 Cómo trabajan juntos (Agente 1 ⇄ Agente 2)</strong>
        <span class="badge badge-info" id="team-support-orchestrator" style="font-size:10px">n8n SOAR + RabbitMQ: avisos externos</span>
      </div>
      <div class="agent-howto-box">
        <strong>Flujo automático:</strong> 1) Centinela descarta falsas alarmas al instante → 2) Si detecta peligro real, escala el caso al Comandante → 3) Tú apruebas o rechazas las acciones críticas.
      </div>
      <div id="team-handoffs-list" class="agent-live-list"></div>
    </div>
  </div>
</div>
    `;
  }

  destroy() {
    this.vm.destroy();
  }
}
