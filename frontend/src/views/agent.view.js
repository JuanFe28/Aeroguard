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
    document.title = 'AeroGuard — Centro Agéntico IA';
    const tabParam = query?.tab ? `?tab=${query.tab}` : '';
    container.innerHTML = Layout.renderShell(`#/agent${tabParam}`, 'Centro Agéntico IA · 2 Agentes');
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
  <!-- Barra única compacta de control del Agente -->
  <div class="agent-ws-header">
    <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
      <span class="badge badge-info" id="agent-ws-autonomy-badge" style="font-size:11px">SUPERVISADO (HITL)</span>
      <button type="button" class="btn btn-secondary btn-sm" id="btn-agent-ws-autonomy-toggle">Activar Autónomo Total</button>
      <span class="badge badge-success" id="agent-ws-killswitch-badge" style="font-size:11px">KILL SWITCH OFF</span>
      <button type="button" class="btn btn-danger btn-sm" id="btn-agent-ws-killswitch" title="Parada de emergencia para congelar acciones autónomas y escrituras (solo Administrador)">🛑 Kill Switch</button>
      <span id="agent-ws-llmops" style="font-size:11px;color:var(--text-muted);font-family:var(--font-mono)">
        19 herramientas · cargando...
      </span>
    </div>
    <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
      <label for="agent-ws-session-select" class="sr-only" style="position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0)">Sesión agéntica</label>
      <select id="agent-ws-session-select" class="form-select" style="width:210px;font-size:11px"></select>
      <button type="button" class="btn btn-primary btn-sm" id="btn-agent-ws-new-session">+ Nueva</button>
    </div>
  </div>

  <div class="agent-demo-guide" role="note" aria-label="Guía rápida de demostración">
    <strong>Guía rápida</strong>
    <span><b>1.</b> Abre <b>Agente 1</b> y pulsa una prueba sintética.</span>
    <span><b>2.</b> Abre <b>Agente 2</b> y pide un análisis administrativo.</span>
    <span><b>3.</b> Revisa <b>Conexión / Handoffs</b> para ver la colaboración.</span>
  </div>

  <div id="agent-ws-killswitch-banner" class="agent-killswitch-banner" role="alert" hidden></div>

  <!-- Cabecera de Equipo Multi-Agente (2 Agentes Conectados + Demos Rápidas) -->
  <section id="agent-team-header" class="agent-team-grid" aria-label="Equipo de 2 Agentes Conectados">
    <div id="agent-team-card-sentinel" class="agent-team-card sentinel">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
        <strong style="font-size:13px;color:var(--text-primary)">🛡️ Agente 1 · Centinela</strong>
        <span class="badge badge-success" id="sentinel-status-badge" style="font-size:10px">ONLINE · AUTO</span>
      </div>
      <div style="font-size:11px;color:var(--text-secondary)">Reactivo determinista · Validación automática · 0 tokens LLM</div>
      <div id="sentinel-card-metrics" style="font-size:11px;font-family:var(--font-mono);color:var(--text-accent)">
        0 evaluados · 0 ruido filtrado · 0 escalados
      </div>
      <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">
        <button type="button" class="btn btn-secondary btn-sm" id="btn-sentinel-auto-toggle" style="font-size:11px">Pausar Auto</button>
        <button type="button" class="btn btn-primary btn-sm" id="btn-open-agent-sentinel" style="font-size:11px">Abrir Agente 1</button>
      </div>
    </div>

    <div id="agent-team-connector" class="agent-team-connector">
      <strong style="font-size:11px;color:var(--warning)">🔗 Escalado automático (Handoff) ⇄ Verificación de metas</strong>
      <div id="team-handoff-counters" style="font-size:10px;font-family:var(--font-mono);color:var(--text-secondary)">
        0 escalados · 0 consultas inversas
      </div>
      <div style="display:flex;flex-direction:column;gap:5px;width:100%">
        <button type="button" class="btn btn-secondary btn-sm" id="btn-demo-sentinel-bird" style="font-size:11px">🐦 Probar Agente 1 (Filtro automático)</button>
        <button type="button" class="btn btn-primary btn-sm" id="btn-demo-team-handoff" style="font-size:11px">🚨 Probar Flujo Agente 1 -&gt; Agente 2</button>
      </div>
    </div>

    <div id="agent-team-card-commander" class="agent-team-card commander active-agent">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
        <strong style="font-size:13px;color:var(--text-primary)">🧠 Agente 2 · Comandante Táctico</strong>
        <span class="badge badge-info" id="commander-status-badge" style="font-size:10px">SUPERVISADO HITL</span>
      </div>
      <div style="font-size:11px;color:var(--text-secondary)">Deliberativo / Proactivo · Semiautomático HITL (LangGraph + RAG + 19 tools)</div>
      <div id="commander-card-metrics" style="font-size:11px;font-family:var(--font-mono);color:var(--text-accent)">
        0 trazas · 0 HITL pendientes · deterministic
      </div>
      <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">
        <button type="button" class="btn btn-primary btn-sm" id="btn-open-agent-commander" style="font-size:11px">Abrir Agente 2</button>
      </div>
    </div>
  </section>

  <!-- Selector Directo de Vista Multi-Agente -->
  <div class="agent-ws-mode-tabs" role="tablist" aria-label="Acceso directo a cada agente">
    <button type="button" class="agent-ws-mode-btn active" id="tab-btn-workspace-commander" data-workspace-view="commander" role="tab">🧠 Agente 2: Comandante</button>
    <button type="button" class="agent-ws-mode-btn" id="tab-btn-workspace-sentinel" data-workspace-view="sentinel" role="tab">🛡️ Agente 1: Centinela</button>
    <button type="button" class="agent-ws-mode-btn" id="tab-btn-workspace-handoffs" data-workspace-view="handoffs" role="tab">🔗 Conexión / Handoffs</button>
  </div>

  <!-- VISTA 1: Agente 2 · Comandante Táctico (Split Workspace) -->
  <div id="agent-view-commander" class="agent-workspace-pane">
    <div class="agent-ws-grid">
      <!-- Columna Izquierda: Conversación Operativa -->
      <section class="agent-chat-panel" aria-label="Conversación operativa con el Agente IA">
        <div class="agent-quick-strip">
          <button type="button" class="btn btn-secondary btn-sm" data-ws-prompt="sim_and_contain" style="font-size:11px">🚀 Simular + Contener</button>
          <button type="button" class="btn btn-secondary btn-sm" data-ws-prompt="analyze_real" style="font-size:11px">🎯 Analizar BD</button>
          <button type="button" class="btn btn-secondary btn-sm" data-ws-prompt="gen_pdf" style="font-size:11px">📄 Reporte PDF</button>
          <button type="button" class="btn btn-secondary btn-sm" data-ws-prompt="sec_test" style="font-size:11px">🛡️ Guardrail</button>
        </div>

        <div id="agent-ws-messages" class="agent-chat-messages" aria-live="polite"></div>

        <div class="agent-composer">
          <label for="agent-ws-input" class="sr-only" style="position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0)">Orden directa al Agente IA</label>
          <textarea id="agent-ws-input" class="form-input" rows="2" maxlength="1000"
            placeholder="Escribe una orden operativa (Enter para enviar · Shift+Enter para salto de línea)..."></textarea>
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
            <span style="font-size:10px;color:var(--text-muted)">Crea alertas, geocercas, reportes PDF o simula drones en vivo</span>
            <button type="button" class="btn btn-primary btn-sm" id="btn-agent-ws-send">Enviar al Agente</button>
          </div>
        </div>
      </section>

      <!-- Columna Derecha: Mapa Táctico, HITL, Memoria y Sistema -->
      <aside class="agent-live-panel" aria-label="Impacto en tiempo real en sistema AeroGuard">
        <div class="agent-live-tabs" role="tablist">
          <button type="button" class="agent-tab-btn active" data-agent-tab="map" role="tab">🗺️ Mapa</button>
          <button type="button" class="agent-tab-btn" id="agent-ws-tab-btn-actions" data-agent-tab="actions" role="tab">⚡ Acciones</button>
          <button type="button" class="agent-tab-btn" data-agent-tab="memory" role="tab">🧠 Memoria</button>
          <button type="button" class="agent-tab-btn" data-agent-tab="llmops" role="tab">📊 Sistema</button>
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

            <div class="agent-live-card" style="gap:6px" role="region" aria-label="Simulador táctico rápido">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap">
                <strong style="font-size:11px;color:var(--text-primary)">🧪 Simulador Rápido BD</strong>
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

            <div id="agent-ws-live-state" class="agent-live-list"></div>
          </div>

          <div id="agent-ws-tab-actions" class="agent-tab-pane" hidden>
            <div id="agent-ws-actions-list" class="agent-live-list"></div>
          </div>

          <div id="agent-ws-tab-memory" class="agent-tab-pane" hidden>
            <div class="agent-live-card" style="gap:6px">
              <strong style="font-size:12px">Registrar hecho operativo o excepción</strong>
              <input type="text" id="agent-ws-mem-key" class="form-input" placeholder="Clave (ej: dron_utm_norte)" />
              <input type="text" id="agent-ws-mem-content" class="form-input" placeholder="Descripción verificable del sitio..." />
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

  <!-- VISTA 2: Agente 1 · Centinela (Evaluador Interactivo + 4 Metas + Bitácora) -->
  <div id="agent-view-sentinel" class="agent-workspace-pane" hidden>
    <div class="agent-sentinel-layout">
      <section class="agent-sentinel-card" aria-label="Evaluador directo Agente 1 Centinela">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
          <strong style="font-size:14px">🛡️ Panel Directo — Agente 1 (Centinela)</strong>
          <span class="badge badge-success" style="font-size:10px">4 Metas + ML · 0 tokens</span>
        </div>
        <div style="display:flex;gap:6px;flex-wrap:wrap">
          <button type="button" class="btn btn-secondary btn-sm" data-sentinel-preset="bird">🐦 Ave inofensiva</button>
          <button type="button" class="btn btn-secondary btn-sm" data-sentinel-preset="normal">✈️ Vuelo normal</button>
          <button type="button" class="btn btn-danger btn-sm" data-sentinel-preset="critical">🚨 Intrusión crítica &gt;120 m</button>
        </div>
        <div style="display:flex;flex-direction:column;gap:4px">
          <label for="sentinel-detection-select" style="font-size:11px;color:var(--text-secondary)">O seleccionar detección real activa en BD:</label>
          <select id="sentinel-detection-select" class="form-select" style="font-size:11px">
            <option value="">Usar telemetría manual abajo</option>
          </select>
        </div>
        <div style="display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px">
          <div>
            <label for="sentinel-drone-id" style="font-size:10px;color:var(--text-muted)">ID Contacto</label>
            <input type="text" id="sentinel-drone-id" class="form-input" value="UAV-SENTINEL-01" />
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
            Escalar a Agente 2 si viola metas críticas
          </label>
        </div>
        <button type="button" class="btn btn-primary" id="btn-sentinel-evaluate">🛡️ Evaluar con Agente 1</button>
        <div id="sentinel-eval-result" class="agent-live-list"></div>
      </section>

      <section class="agent-sentinel-card" aria-label="Bitácora en vivo del Agente 1">
        <strong style="font-size:13px">📡 Bitácora en vivo del Agente 1 (Centinela)</strong>
        <div id="sentinel-events-list" class="agent-live-list"></div>
      </section>
    </div>
  </div>

  <!-- VISTA 3: Conexión / Handoffs Agente 1 <-> Agente 2 -->
  <div id="agent-view-handoffs" class="agent-workspace-pane" hidden>
    <div class="agent-sentinel-card">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
        <strong style="font-size:14px">🔗 Historial de Conexión Bidireccional (Agente 1 ⇄ Agente 2)</strong>
        <span class="badge badge-info" id="team-support-orchestrator" style="font-size:10px">n8n SOAR + RabbitMQ: orquestador externo de apoyo</span>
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
