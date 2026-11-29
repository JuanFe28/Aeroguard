/**
 * AeroGuard — Centro Agéntico IA Dedicado (#/agent)
 */

import { Layout } from '../app.js';
import { AgentWorkspaceViewModel } from '../viewmodels/agent.viewmodel.js';

export class AgentView {
  constructor() {
    this.vm = new AgentWorkspaceViewModel();
  }

  async render(container) {
    document.title = 'AeroGuard — Centro Agéntico IA';
    container.innerHTML = Layout.renderShell('#/agent', 'Centro Agéntico IA');
    Layout.bindShellEvents();

    const pageContent = document.getElementById('page-content');
    pageContent.innerHTML = this._template();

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
  <!-- Header del Agente -->
  <div class="agent-ws-header">
    <div>
      <h2 style="margin:0;display:flex;align-items:center;gap:8px;font-size:18px">
        <span>🤖</span> Centro de Mando — Agente IA C-UAS
      </h2>
      <div id="agent-ws-llmops" style="font-size:11px;color:var(--text-muted);font-family:var(--font-mono);margin-top:2px">
        Cargando telemetría LLMOps...
      </div>
    </div>
    <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
      <span class="badge badge-info" id="agent-ws-autonomy-badge" style="font-size:11px">SUPERVISADO (HITL)</span>
      <button type="button" class="btn btn-secondary btn-sm" id="btn-agent-ws-autonomy-toggle">Activar Autónomo Total</button>
      <label for="agent-ws-session-select" class="sr-only" style="position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0)">Sesión agéntica</label>
      <select id="agent-ws-session-select" class="form-select" style="width:200px;font-size:11px"></select>
      <button type="button" class="btn btn-primary btn-sm" id="btn-agent-ws-new-session">+ Nueva Conversación</button>
    </div>
  </div>

  <!-- Simulador Rápido Integrado -->
  <div class="agent-ws-simbar" role="region" aria-label="Control en vivo de entorno PostgreSQL">
    <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
      <span style="font-family:var(--font-mono);font-size:11px;font-weight:700;color:var(--text-primary)">🧪 ENTORNO OPERATIVO EN VIVO</span>
      <span class="badge badge-info" id="agent-ws-sim-badge" style="font-size:10px">Cargando BD...</span>
    </div>
    <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
      <label for="agent-ws-sim-select" class="sr-only" style="position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0)">Escenario</label>
      <select id="agent-ws-sim-select" class="form-select" style="width:220px;font-size:11px">
        <option value="critical_airport_intrusion">Intrusión crítica Palonegro (172 m)</option>
        <option value="bird_false_positive">Falso positivo aviar (42 m)</option>
        <option value="authorized_utm_flight">Vuelo UTM autorizado (95 m)</option>
        <option value="multi_threat_wave">Oleada multi-amenaza (3 contactos)</option>
      </select>
      <button type="button" class="btn btn-primary btn-sm" id="btn-agent-ws-sim-inject">Inyectar Escenario</button>
      <button type="button" class="btn btn-secondary btn-sm" id="btn-agent-ws-stream-toggle">Stream En Vivo</button>
      <button type="button" class="btn btn-danger btn-sm" id="btn-agent-ws-sim-reset">Limpiar Incidentes</button>
    </div>
  </div>

  <!-- Split Workspace: Chat/Acciones vs Mapa/Estado Vivo -->
  <div class="agent-ws-grid">
    <!-- Columna Izquierda: Conversación y Ejecución Real -->
    <section class="agent-chat-panel" aria-label="Conversación operativa con el Agente IA">
      <div style="padding:10px 14px;border-bottom:1px solid var(--border-card);display:flex;flex-wrap:wrap;gap:6px;background:rgba(13,20,38,0.7)">
        <button type="button" class="btn btn-secondary btn-sm" data-ws-prompt="sim_and_contain" style="font-size:11px">🚀 Simular + Contener</button>
        <button type="button" class="btn btn-secondary btn-sm" data-ws-prompt="analyze_real" style="font-size:11px">🎯 Analizar BD Real</button>
        <button type="button" class="btn btn-secondary btn-sm" data-ws-prompt="audit_bird" style="font-size:11px">🕊️ Auditar Ave BD</button>
        <button type="button" class="btn btn-secondary btn-sm" data-ws-prompt="gen_pdf" style="font-size:11px">📄 Reporte PDF + Sensores</button>
        <button type="button" class="btn btn-secondary btn-sm" data-ws-prompt="shift_brief" style="font-size:11px">📋 Briefing Turno</button>
        <button type="button" class="btn btn-secondary btn-sm" data-ws-prompt="sec_test" style="font-size:11px">🛡️ Probar Guardrail</button>
      </div>

      <div id="agent-ws-messages" class="agent-chat-messages" aria-live="polite"></div>

      <div class="agent-composer">
        <label for="agent-ws-input" style="font-size:11px;color:var(--text-muted)">
          Orden directa al Agente IA (Enter para enviar · Shift+Enter para salto de línea)
        </label>
        <textarea id="agent-ws-input" class="form-input" rows="2" maxlength="1000"
          placeholder="Ej: Crea alerta sobre Palonegro, pon ACO-BOGOTA-04 en mantenimiento o propón geocerca temporal..."></textarea>
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
          <button type="button" class="btn btn-secondary btn-sm" id="btn-agent-ws-proactive">⚡ Disparar Respuesta Proactiva CRITICAL</button>
          <button type="button" class="btn btn-primary" id="btn-agent-ws-send">Enviar al Agente</button>
        </div>
      </div>
    </section>

    <!-- Columna Derecha: Mapa Táctico, HITL, Memoria y LLMOps -->
    <aside class="agent-live-panel" aria-label="Impacto en tiempo real en sistema AeroGuard">
      <div class="agent-live-tabs" role="tablist">
        <button type="button" class="agent-tab-btn active" data-agent-tab="map" role="tab">🗺️ Mapa y BD</button>
        <button type="button" class="agent-tab-btn" data-agent-tab="actions" role="tab">⚡ Acciones e HITL</button>
        <button type="button" class="agent-tab-btn" data-agent-tab="memory" role="tab">🧠 Memoria</button>
        <button type="button" class="agent-tab-btn" data-agent-tab="llmops" role="tab">📊 MCP y Eval 24</button>
      </div>

      <div class="agent-live-body">
        <div id="agent-ws-tab-map" class="agent-tab-pane">
          <div id="agent-ws-map" class="agent-ws-map-box"></div>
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
          <div class="agent-live-card" style="gap:6px">
            <div id="agent-ws-eval-box" style="font-family:var(--font-mono);font-size:11px">Eval Suite (24 casos)</div>
            <button type="button" class="btn btn-primary btn-sm" id="btn-agent-ws-eval-run">Ejecutar Eval 24 casos</button>
          </div>
          <div id="agent-ws-mcp-list" class="agent-live-list"></div>
        </div>
      </div>
    </aside>
  </div>
</div>
    `;
  }

  destroy() {
    this.vm.destroy();
  }
}
