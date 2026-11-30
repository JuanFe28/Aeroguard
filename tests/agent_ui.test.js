import test from 'node:test';
import assert from 'node:assert/strict';

globalThis.window = {
  addEventListener: () => {},
  removeEventListener: () => {},
  location: { origin: 'http://localhost:8000', hash: '#/dashboard' },
};
globalThis.location = globalThis.window.location;
globalThis.localStorage = { getItem: () => null, setItem: () => {}, removeItem: () => {} };

function makeClassList() {
  const _set = new Set();
  return {
    toggle(cls, on) { if (on) _set.add(cls); else _set.delete(cls); },
    contains(cls) { return _set.has(cls); },
    add(cls) { _set.add(cls); },
    remove(cls) { _set.delete(cls); },
  };
}

const elements = new Map();
function element(id) {
  if (!elements.has(id)) {
    elements.set(id, {
      id,
      hidden: true,
      textContent: '',
      className: '',
      style: {},
      classList: makeClassList(),
      children: [],
      appendChild(child) {
        this.children.push(child);
      },
      replaceChildren() {
        this.children = [];
      },
    });
  }
  return elements.get(id);
}

globalThis.document = {
  getElementById: id => element(id),
  createElement: type => ({ type, textContent: '', style: {}, classList: makeClassList() }),
  querySelectorAll: () => [],
};

const { Layout, Toast } = await import('../frontend/src/app.js');
const { DashboardViewModel } = await import('../frontend/src/viewmodels/dashboard.viewmodel.js');
const { AgentWorkspaceViewModel } = await import('../frontend/src/viewmodels/agent.viewmodel.js');
const { AgentView } = await import('../frontend/src/views/agent.view.js');
const { DashboardView } = await import('../frontend/src/views/dashboard.view.js');

test('renderiza respuesta agéntica LangGraph, citas RAG y herramientas sin HTML arbitrario', () => {
  const vm = new DashboardViewModel();
  vm.state.agentLlmOps = {
    total_runs: 4,
    blocked_input_count: 1,
    blocked_output_count: 0,
    avg_latency_ms: 14.2,
    rag_status: { vector_backend: 'qdrant_embedded', indexed_chunks: 8 },
  };
  vm.state.agentResult = {
    engine: 'langgraph',
    provider: 'deterministic',
    vector_backend: 'qdrant_embedded',
    guardrails: { input_passed: true, output_passed: true },
    output: {
      recommended_action: 'NOTIFICAR_Y_VERIFICAR',
      priority: 'CRITICAL',
      summary: 'Contacto sobre 120 m requiere verificación humana.',
    },
    tools_called: ['get_operational_snapshot', 'evaluate_goal_agent'],
    rag_citations: [
      { source: '01_protocolos_operativos_cuas.md', section: 'Escalamiento', score: 0.91 },
      { source: 'xss.md', section: '<script>alert(1)</script>', score: 0.72 },
    ],
    telemetry_trace: { total_latency_ms: 14.2, estimated_tokens: 110 },
  };

  vm._renderAgentMonitor();

  assert.match(element('agent-llmops-summary').textContent, /4 ejecuciones.*1 bloqueos.*qdrant_embedded/);
  assert.equal(element('agent-guardrail-badge').textContent, 'GUARDRAIL OK');
  assert.equal(element('agent-monitor-result').hidden, false);
  assert.equal(element('agent-res-action').textContent, 'NOTIFICAR Y VERIFICAR');
  assert.match(element('agent-res-trace').textContent, /langgraph.*deterministic.*14\.2 ms/);
  assert.equal(element('agent-res-citations').children.length, 2);
  assert.match(element('agent-res-citations').children[1].textContent, /<script>alert\(1\)<\/script>/);
});

test('muestra estado bloqueado cuando el Guardrail rechaza la consulta', () => {
  const vm = new DashboardViewModel();
  vm.state.agentResult = {
    engine: 'langgraph',
    provider: 'guardrail_policy',
    guardrails: { input_passed: false, output_passed: true },
    output: {
      recommended_action: 'BLOQUEADO_POR_GUARDRAIL',
      priority: 'BLOCKED',
      summary: 'Prompt injection detectado.',
    },
    tools_called: [],
    rag_citations: [],
    telemetry_trace: { total_latency_ms: 2.1, estimated_tokens: 0 },
  };

  vm._renderAgentMonitor();

  assert.equal(element('agent-guardrail-badge').textContent, 'BLOQUEADO IN');
  assert.equal(element('agent-res-priority').className, 'badge badge-danger');
});

test('renderiza spans visuales, artefactos PDF, tarjetas HITL, memoria y eval sin XSS', () => {
  const vm = new DashboardViewModel();
  vm.state.agentLlmOps = {
    total_runs: 7,
    blocked_input_count: 1,
    blocked_output_count: 0,
    avg_latency_ms: 19.5,
    rag_status: { vector_backend: 'qdrant_embedded', indexed_chunks: 14 },
  };
  vm.state.agentResult = {
    engine: 'langgraph',
    provider: 'deepseek',
    iterations: 2,
    retries: 1,
    guardrails: { input_passed: true, output_passed: true },
    output: {
      recommended_action: 'APROBACION_HUMANA_REQUERIDA',
      priority: 'HIGH',
      summary: 'Geocerca pre-armada y PDF generado.',
    },
    tools_called: ['create_temp_geofence', 'generate_forensic_report'],
    rag_citations: [{ source: '01_protocolos_operativos_cuas.md', section: 'Escalamiento', score: 0.94 }],
    artifacts: [
      {
        report_id: 'rep-001',
        format: 'pdf',
        title: 'Reporte Forense <img src=x onerror=alert(1)>',
        file_url: '/api/v1/reports/rep-001/download',
        sha256: 'abc123def4567890',
      },
    ],
    telemetry_trace: {
      total_latency_ms: 34.8,
      estimated_tokens: 260,
      spans: [
        { span: 'perceive', status: 'ok', duration_ms: 4.2, detail: 'ltm=1' },
        { span: 'tool:create_temp_geofence', status: 'ok', duration_ms: 14.5, detail: 'pending_approval' },
      ],
    },
  };
  vm.state.agentActions = [
    {
      id: 'act-hitl-1',
      action_type: 'create_temp_geofence',
      risk_level: 'high',
      summary: 'Zona temporal <img src=x onerror=alert(1)>',
    },
  ];
  vm.state.agentMemories = [
    {
      id: 'mem-1',
      category: 'authorized_exception',
      key: 'dron_utm',
      content: 'Excepción fotogramétrica <img src=x onerror=alert(1)>',
    },
  ];
  vm.state.agentEval = {
    total: 18,
    passed: 18,
    score_pct: 100.0,
    status: 'passed',
    categories: { tool_calling_loop: { passed: 3, total: 3 } },
  };

  vm._renderAgentMonitor();

  assert.match(element('agent-res-trace').textContent, /langgraph.*deepseek.*34\.8 ms.*2 iter.*1 reint/);
  assert.equal(element('agent-res-spans').children.length, 2);
  assert.match(element('agent-res-spans').children[1].textContent, /tool:create_temp_geofence.*14\.5 ms/);

  assert.equal(element('agent-res-artifacts').children.length, 1);
  assert.match(element('agent-res-artifacts').children[0].textContent, /SHA256:abc123def456/);
  assert.match(element('agent-res-artifacts').children[0].textContent, /<img src=x onerror=alert\(1\)>/);

  assert.equal(element('agent-hitl-actions').children.length, 1);
  assert.match(element('agent-hitl-actions').children[0].textContent, /create_temp_geofence/);
  assert.match(element('agent-hitl-actions').children[0].textContent, /<img src=x onerror=alert\(1\)>/);

  assert.equal(element('agent-memory-list').children.length, 1);
  assert.match(element('agent-memory-list').children[0].textContent, /dron_utm.*<img src=x onerror=alert\(1\)>/);

  assert.match(element('agent-eval-summary').textContent, /18\/18 \(100%\).*PASSED/);
});

test('renderiza modo de autonomía dual, hilo conversacional e impacto real sin XSS', () => {
  const vm = new DashboardViewModel();
  vm.state.agentAutonomyMode = 'autonomous';
  vm.state.simulationStatus = {
    active_zones: 5,
    active_sensors: 4,
    total_sensors: 5,
    active_detections: 2,
    open_alerts: 1,
    stream_running: true,
  };
  vm.state.agentChatHistory = [
    { role: 'user', text: 'Analiza <script>alert(2)</script>' },
    { role: 'agent', action: 'CREAR_GEOCERCA', text: 'Geocerca aplicada sobre DET-01 <img src=x>' },
  ];
  vm.state.agentResult = {
    engine: 'langgraph',
    provider: 'gemini',
    autonomy_mode: 'autonomous',
    guardrails: { input_passed: true, output_passed: true },
    output: {
      recommended_action: 'ACCION_OPERATIVA_EJECUTADA',
      priority: 'CRITICAL',
      summary: 'Contención autónoma ejecutada.',
    },
    tools_called: ['inspect_detection_full', 'create_temp_geofence'],
    executed_actions: [
      { action_type: 'create_temp_geofence', decided_by: 'agente-autonomo' },
    ],
    proposed_actions: [],
    artifacts: [{ format: 'pdf' }],
    rag_citations: [],
    telemetry_trace: { spans: [], total_latency_ms: 42.1, estimated_tokens: 180 },
  };

  vm._renderAgentMonitor();

  assert.equal(element('agent-autonomy-badge').textContent, 'AUTÓNOMO TOTAL');
  assert.match(element('sim-status-badge').textContent, /5 zonas · 4\/5 sensores · 2 det · 1 alertas · STREAM EN VIVO/);
  assert.equal(element('agent-chat-thread').hidden, false);
  assert.equal(element('agent-chat-thread').children.length, 2);
  assert.match(element('agent-chat-thread').children[0].textContent, /<script>alert\(2\)<\/script>/);
  assert.equal(element('agent-action-impact').children.length, 2);
  assert.match(element('agent-action-impact').children[0].textContent, /EJECUTADO: create_temp_geofence \(agente-autonomo\)/);
  assert.match(element('agent-action-impact').children[1].textContent, /REPORTE: PDF/);
});

test('AgentWorkspaceViewModel renderiza centro agéntico con pruebas de acción, HITL, foco mapa y sin XSS', () => {
  const vm = new AgentWorkspaceViewModel();
  let flewTo = null;
  vm._map = {
    flyTo(coords, zoom) {
      flewTo = { coords, zoom };
    },
  };
  vm.state.autonomyMode = 'supervised';
  vm.state.mcpTools = Array.from({ length: 19 }, (_, idx) => ({ name: `tool_${idx}`, description: 'ok' }));
  vm.state.actions = [
    { id: 'act-1', action_type: 'create_temp_geofence', status: 'pending_approval', summary: 'Geocerca Palonegro' },
  ];
  vm.state.memories = [
    { id: 'mem-1', category: 'site_fact', key: 'palonegro', content: 'Sector torre <img src=x onerror=alert(9)>' },
  ];
  vm.state.messages.push({ role: 'user', text: 'Simula dron <script>alert(1)</script>', timestamp: '13:45' });
  vm._pushAgentResponseMessage({
    provider: 'gemini',
    engine: 'langgraph',
    autonomy_mode: 'supervised',
    iterations: 2,
    telemetry_trace: { total_latency_ms: 88.4, spans: [] },
    tools_called: ['trigger_simulation_scenario', 'inspect_detection_full', 'create_temp_geofence'],
    output: {
      summary: 'Escenario simulado y geocerca propuesta sobre Palonegro.',
      recommended_action: 'APROBACION_HUMANA_REQUERIDA',
      priority: 'CRITICAL',
    },
    executed_actions: [
      { action_type: 'trigger_simulation_scenario', summary: 'Palonegro activo' },
    ],
    proposed_actions: [
      { id: 'act-1', action_type: 'create_temp_geofence', status: 'pending_approval', summary: 'Geocerca 400 m <svg onload=alert(3)>' },
    ],
    ui_effects: {
      focus_coords: { latitude: 7.1241, longitude: -73.1848, zoom: 14, label: 'Palonegro' },
      action_proofs: [
        {
          kind: 'executed',
          action_type: 'trigger_simulation_scenario',
          title: 'Escenario táctico simulado en BD',
          detail: 'critical_airport_intrusion: 1 det. / 1 alertas',
          target_route: '#/detections',
          coords: { latitude: 7.1241, longitude: -73.1848, zoom: 14, label: 'Palonegro' },
        },
      ],
    },
  });

  vm.renderAll();
  const fc = vm.state.messages[1].ui_effects.focus_coords;
  vm.focusMapOn(fc.latitude, fc.longitude, fc.zoom, fc.label);

  assert.equal(element('agent-ws-autonomy-badge').textContent, 'SUPERVISADO (HITL)');
  assert.match(element('agent-ws-llmops').textContent, /19 herramientas reales/);
  assert.equal(element('agent-ws-messages').children.length, 2);
  assert.match(element('agent-ws-messages').children[0].textContent, /<script>alert\(1\)<\/script>/);
  assert.match(element('agent-ws-messages').children[1].textContent, /trigger_simulation_scenario/);
  assert.equal(element('agent-ws-actions-list').children.length, 1);
  assert.equal(element('agent-ws-mem-list').children.length, 1);
  assert.match(element('agent-ws-mem-list').children[0].textContent, /<img src=x onerror=alert\(9\)>/);
  assert.equal(element('agent-ws-mcp-list').children.length, 19);
  assert.deepEqual(flewTo, { coords: [7.1241, -73.1848], zoom: 14 });
});

test('Kill Switch controla visibilidad RBAC, banner de emergencia, topbar pill y error 423 Locked sin XSS', async () => {
  const savedCreateEl = globalThis.document.createElement;
  const savedAuthGetUser = localStorage.getItem;
  const savedToastShow = Toast.show;
  const toasts = [];
  Toast.show = (msg, type) => { toasts.push({ msg, type }); };
  try {
    // Rol operador (no admin): botón de Kill Switch oculto/deshabilitado
    localStorage.getItem = (k) => (k === 'ag_user' ? JSON.stringify({ role: 'operator', username: 'op1' }) : null);
    const vmOp = new AgentWorkspaceViewModel();
    vmOp.state.killSwitch = { active: true, reason: 'Incidencia <script>alert(7)</script>', updated_by: 'admin' };
    vmOp.renderHeader();
    assert.equal(element('btn-agent-ws-killswitch').hidden, true);
    assert.equal(element('btn-agent-ws-killswitch').disabled, true);
    assert.equal(element('agent-ws-killswitch-badge').textContent, 'KILL SWITCH ACTIVO');
    assert.equal(element('agent-ws-killswitch-banner').hidden, false);
    assert.match(element('agent-ws-killswitch-banner').textContent, /<script>alert\(7\)<\/script>/);

    const dashVmOp = new DashboardViewModel();
    dashVmOp.state.agentKillSwitch = { active: true, reason: 'Emergencia' };
    dashVmOp._renderAgentKillSwitch();
    assert.equal(element('btn-agent-killswitch').hidden, true);
    assert.equal(element('agent-killswitch-badge').textContent, 'KS ACTIVO');

    // Rol admin: botones habilitados y topbar pill refleja KILL SWITCH ACTIVO
    localStorage.getItem = (k) => (k === 'ag_user' ? JSON.stringify({ role: 'admin', username: 'admin' }) : null);
    vmOp.renderHeader();
    dashVmOp._renderAgentKillSwitch();
    assert.equal(element('btn-agent-ws-killswitch').hidden, false);
    assert.equal(element('btn-agent-ws-killswitch').disabled, false);
    assert.equal(element('btn-agent-killswitch').hidden, false);
    assert.equal(element('btn-agent-killswitch').disabled, false);

    Layout.updateAgentBadge(2, 'autonomous', true);
    assert.equal(element('topbar-agent-text').textContent, '🛑 KILL SWITCH ACTIVO');
    assert.equal(element('topbar-agent-pill').classList.contains('kill-switch-active'), true);
    Layout.updateAgentBadge(0, 'supervised', false);
    assert.equal(element('topbar-agent-text').textContent, '🤖 Agente: SUPERVISADO');
    assert.equal(element('topbar-agent-pill').classList.contains('kill-switch-active'), false);

    // Simular HTTP 423 Locked en confirmAction()
    const savedFetch = globalThis.fetch;
    try {
      globalThis.fetch = async () => ({
        status: 423,
        ok: false,
        json: async () => ({ detail: 'Kill Switch de emergencia activo: aprobación bloqueada.' }),
      });
      vmOp.state.killSwitch = { active: false };
      await vmOp.confirmAction('act-locked-1', true);
      assert.equal(vmOp.state.killSwitch.active, true);
      assert.equal(element('agent-ws-killswitch-badge').textContent, 'KILL SWITCH ACTIVO');
      assert.equal(toasts.some(t => t.type === 'danger' && /Kill Switch/i.test(t.msg)), true);
    } finally {
      globalThis.fetch = savedFetch;
    }

    // Plantillas HTML de las vistas incluyen los nuevos selectores y 19 herramientas
    const wsTpl = new AgentView()._template();
    const dashTpl = new DashboardView()._template();
    assert.match(wsTpl, /id="btn-agent-ws-killswitch"/);
    assert.match(wsTpl, /id="agent-ws-killswitch-banner"/);
    assert.match(wsTpl, /id="agent-ws-llmops-kpis"/);
    assert.match(wsTpl, /id="agent-ws-eval-history"/);
    assert.match(dashTpl, /19 herramientas/);
    assert.match(dashTpl, /id="btn-agent-killswitch"/);
    assert.match(dashTpl, /id="agent-res-feedback"/);
  } finally {
    Toast.show = savedToastShow;
    globalThis.document.createElement = savedCreateEl;
    localStorage.getItem = savedAuthGetUser;
  }
});

test('renderiza spans enriquecidos, botones feedback 👍/👎, loadSession con sender/metadata e historial Eval sin XSS', async () => {
  const makeRichEl = (type) => ({
    type,
    className: '',
    textContent: '',
    style: {},
    classList: makeClassList(),
    children: [],
    handlers: {},
    appendChild(child) { this.children.push(child); },
    replaceChildren() { this.children = []; },
    addEventListener(ev, fn) { this.handlers[ev] = fn; },
    remove() {},
  });
  const savedCreateEl = globalThis.document.createElement;
  const savedFetch = globalThis.fetch;
  const savedToastShow = Toast.show;
  const toasts = [];
  Toast.show = (msg, type) => { toasts.push({ msg, type }); };
  try {
    globalThis.document.createElement = makeRichEl;
    const vm = new AgentWorkspaceViewModel();
    vm.state.sessions = [
      { id: 'sess-99', title: 'Sesión <script>alert(5)</script>', message_count: 14 },
    ];
    vm.state.llmOps = {
      prompt_version: 'cuas-agent-v2.0',
      total_runs: 12,
      blocked_input_count: 1,
      blocked_output_count: 0,
      error_rate_pct: 0.0,
      total_estimated_cost_usd: 0.0145,
      feedback_up_count: 4,
      feedback_down_count: 1,
      satisfaction_pct: 80.0,
    };
    vm.state.evalReport = {
      prompt_version: 'cuas-agent-v2.0',
      total: 28,
      passed: 28,
      score_pct: 100.0,
      delta_pct: 4.2,
      status: 'passed',
    };
    vm.state.evalHistory = [
      {
        prompt_version: 'cuas-agent-v2.0',
        total: 28,
        passed: 28,
        score_pct: 100.0,
        delta_pct: 4.2,
        evaluated_at: '2026-11-29T22:40:00Z',
      },
    ];

    // Mock loadSession + submitTraceFeedback
    let postedFeedback = null;
    globalThis.fetch = async (url, opts = {}) => {
      const urlStr = String(url);
      if (urlStr.includes('/agent/sessions/sess-99')) {
        return {
          status: 200,
          ok: true,
          json: async () => ({
            status: 'success',
            data: {
              id: 'sess-99',
              messages: [
                { sender: 'operator', content: 'Analiza sector norte', created_at: '2026-11-29T22:30:00Z' },
                {
                  sender: 'agent',
                  content: 'Evaluación completada.',
                  metadata: {
                    recommended_action: 'VERIFICAR_DETECCION',
                    priority: 'HIGH',
                    tools_used: ['list_active_detections', 'inspect_detection_full'],
                    citations: ['01_protocolos_operativos_cuas.md#1'],
                    spans: [
                      {
                        span: 'tool:inspect_detection_full',
                        status: 'ok',
                        duration_ms: 11.4,
                        detail: 'ok',
                        input_summary: '{"detection_id":"det-1"} <svg onload=alert(1)>',
                        output_summary: 'threat=CRITICAL',
                      },
                    ],
                  },
                  created_at: '2026-11-29T22:30:05Z',
                },
              ],
            },
          }),
        };
      }
      if (urlStr.includes('/feedback')) {
        postedFeedback = JSON.parse(opts.body || '{}');
        return { status: 200, ok: true, json: async () => ({ status: 'success', data: { feedback_vote: postedFeedback.vote } }) };
      }
      return { status: 200, ok: true, json: async () => ({ status: 'success', data: vm.state.llmOps }) };
    };

    await vm.loadSession('sess-99');
    assert.equal(vm.state.messages.length, 2);
    assert.equal(vm.state.messages[0].role, 'user');
    assert.equal(vm.state.messages[1].role, 'agent');
    assert.deepEqual(vm.state.messages[1].tools_called, ['list_active_detections', 'inspect_detection_full']);
    assert.equal(vm.state.messages[1].spans.length, 1);

    // Agregar respuesta activa con trace_id para probar visor de spans + 👍/👎
    vm._pushAgentResponseMessage({
      trace_id: 'trace-uuid-1234',
      prompt_version: 'cuas-agent-v2.0',
      provider: 'deepseek',
      output: { summary: 'Contención verificada.', recommended_action: 'VERIFICAR_DETECCION', priority: 'HIGH' },
      tools_called: ['list_active_detections'],
      telemetry_trace: {
        total_latency_ms: 35.0,
        spans: [
          {
            span: 'perceive',
            status: 'ok',
            duration_ms: 3.2,
            detail: 'ltm=2',
            input_summary: 'query=Analiza <img src=x>',
            output_summary: 'autonomy=supervised',
          },
        ],
      },
    });

    vm.renderAll();

    // Sesión select muestra message_count = 14
    assert.equal(element('agent-ws-session-select').children.length, 2);
    assert.match(element('agent-ws-session-select').children[1].textContent, /\(14\)/);

    // Burbujas contienen visor colapsable <details> de spans con input_summary/output_summary y barra de feedback 👍/👎
    const lastBubble = element('agent-ws-messages').children[2];
    const detailsEl = lastBubble.children.find(c => c.type === 'details');
    assert.ok(detailsEl, 'Debe renderizar <details> con spans en #/agent');
    const spanTextDump = JSON.stringify(detailsEl);
    assert.match(spanTextDump, /perceive/);
    assert.match(spanTextDump, /IN: query=Analiza <img src=x> \| OUT: autonomy=supervised/);

    const fbBar = lastBubble.children.find(c => c.className === 'agent-feedback-bar');
    assert.ok(fbBar, 'Debe renderizar botones de satisfacción 👍/👎 en #/agent');
    const upBtn = fbBar.children.find(c => c.textContent.includes('👍'));
    assert.ok(upBtn);
    await upBtn.handlers.click();
    assert.deepEqual(postedFeedback, { vote: 'up' });
    assert.equal(vm.state.messages[2].feedback_vote, 'up');

    // Pestaña Sistema muestra KPIs y Eval History con delta
    assert.equal(element('agent-ws-llmops-kpis').children.length, 4);
    assert.match(element('agent-ws-llmops-kpis').children[0].children[0].textContent, /cuas-agent-v2\.0/);
    assert.match(element('agent-ws-llmops-kpis').children[1].children[0].textContent, /\$0\.0145/);
    assert.match(element('agent-ws-eval-box').textContent, /28\/28 = 100%.*Δ \+4\.2%/);
    assert.equal(element('agent-ws-eval-history').children.length, 1);
    assert.match(element('agent-ws-eval-history').children[0].textContent, /cuas-agent-v2\.0.*28\/28.*Δ \+4\.2%/);

    // Dashboard también renderiza feedback y delta
    const dvm = new DashboardViewModel();
    dvm.state.agentEval = vm.state.evalReport;
    dvm.state.agentResult = {
      trace_id: 'trace-dash-1',
      engine: 'langgraph',
      provider: 'deepseek',
      guardrails: { input_passed: true, output_passed: true },
      output: { summary: 'Ok', recommended_action: 'MONITOREAR', priority: 'NORMAL' },
      tools_called: ['get_operational_snapshot'],
      telemetry_trace: { total_latency_ms: 10, estimated_tokens: 50, spans: [] },
    };
    dvm._renderAgentMonitor();
    assert.equal(element('agent-res-feedback').children.length, 3);
    assert.match(element('agent-eval-summary').textContent, /28\/28 \(100%\).*PASSED.*cuas-agent-v2\.0.*Δ \+4\.2%/);
  } finally {
    Toast.show = savedToastShow;
    globalThis.document.createElement = savedCreateEl;
    globalThis.fetch = savedFetch;
  }
});

test('organización multi-agente expone acceso directo a Agente 1 y Agente 2, evaluador Centinela, handoffs y escape XSS', async () => {
  const makeRichEl = (type) => ({
    type,
    className: '',
    textContent: '',
    style: {},
    classList: makeClassList(),
    children: [],
    handlers: {},
    appendChild(child) { this.children.push(child); },
    replaceChildren() { this.children = []; },
    addEventListener(ev, fn) { this.handlers[ev] = fn; },
    remove() {},
  });
  const savedCreateEl = globalThis.document.createElement;
  const savedFetch = globalThis.fetch;
  const savedToastShow = Toast.show;
  const toasts = [];
  Toast.show = (msg, type) => { toasts.push({ msg, type }); };

  try {
    globalThis.document.createElement = makeRichEl;

    // 1. Menú lateral muestra un solo acceso 'Agentes', Dashboard enlaza ambos y AgentView expone el selector simplificado
    const navOp = Layout._getNavItems('operator').flatMap(s => s.items || []);
    const navAn = Layout._getNavItems('analyst').flatMap(s => s.items || []);
    for (const items of [navOp, navAn]) {
      const aItem = items.find(i => i.id === 'agent');
      assert.equal(items.filter(i => i.matchPath === '#/agent').length, 1, 'Sidebar debe tener un solo menú Agentes');
      assert.ok(aItem, 'Sidebar debe incluir el menú unificado Agentes');
      assert.equal(aItem.path, '#/agent');
      assert.equal(aItem.label, 'Agentes');
      assert.equal(Layout._isNavItemActive(aItem, '#/agent?tab=sentinel'), true);
      assert.equal(Layout._isNavItemActive(aItem, '#/agent?tab=commander'), true);
    }

    const dashTpl = new DashboardView()._template();
    assert.match(dashTpl, /href="#\/agent\?tab=sentinel"[^>]*id="btn-open-sentinel-from-lab"/);
    assert.match(dashTpl, /href="#\/agent\?tab=commander"[^>]*id="btn-open-agent-workspace"/);

    const wsTpl = new AgentView()._template();
    for (const reqId of [
      'agent-team-header',
      'agent-view-sentinel',
      'agent-view-handoffs',
      'sentinel-preset-summary',
      'btn-sentinel-evaluate',
      'btn-demo-sentinel-bird',
      'btn-demo-team-handoff',
    ]) {
      assert.ok(wsTpl.includes(`id="${reqId}"`), `AgentView debe incluir #${reqId}`);
    }
    assert.ok(wsTpl.includes('class="agent-advanced-details"'), 'Debe ocultar ajustes técnicos en secciones plegables');

    // 2. applyRouteQuery({ tab: 'sentinel' }) cambia a la vista de Agente 1 y applySentinelPreset actualiza el resumen
    const vm = new AgentWorkspaceViewModel();
    vm.applyRouteQuery({ tab: 'sentinel' });
    assert.equal(vm.state.workspaceView, 'sentinel');
    assert.equal(element('agent-view-sentinel').hidden, false);
    assert.equal(element('agent-view-commander').hidden, true);
    assert.equal(element('agent-view-handoffs').hidden, true);

    vm.applySentinelPreset('critical');
    assert.equal(element('sentinel-altitude').value, '175');
    assert.match(element('sentinel-preset-summary').textContent, /Intrusión crítica/);

    // 3. renderTeamHeader() refleja métricas de los 2 agentes y contadores de handoff
    vm.state.teamOverview = {
      agents_count: 2,
      kill_switch: { active: false },
      agent_1_sentinel: { auto_mode: true, total_evaluated: 10, noise_dismissed: 7, escalated: 3, avg_latency_ms: 1.8 },
      agent_2_commander: { autonomy_mode: 'supervised', tools_count: 19, prompt_version: 'cuas-agent-v2.1' },
      connection: {
        sentinel_to_commander_count: 3,
        commander_to_sentinel_count: 2,
        recent_handoffs: [
          {
            direction: 'sentinel_to_commander',
            drone_id: 'UAV-CRIT-7',
            threat_level: 'CRITICAL',
            latency_ms: 2.1,
            created_at: '2026-11-30T10:00:00Z',
          },
        ],
      },
      support_orchestrator: {
        name: 'n8n SOAR + RabbitMQ',
        role: 'Orquestador externo de flujos/notificaciones de apoyo (no es un tercer agente).',
      },
    };
    vm.renderTeamHeader();
    assert.equal(element('sentinel-status-badge').textContent, 'ONLINE · AUTO');
    assert.match(element('sentinel-card-metrics').textContent, /10 evaluados · 7 ruido filtrado · 3 escalados \(1\.8 ms\)/);
    assert.match(element('team-handoff-counters').textContent, /3 escalados \(A1→A2\) · 2 consultas inversas \(A2→A1\)/);

    // 4. evaluateWithSentinel() renderiza las 4 metas, latencia, botón hacia Agente 2, bitácora y escape XSS
    element('sentinel-detection-select').value = '';
    element('sentinel-drone-id').value = 'UAV-XSS-<script>alert(1)</script>';
    element('sentinel-altitude').value = '178';
    element('sentinel-speed').value = '26';
    element('sentinel-distance').value = '30';
    element('sentinel-class').value = 'diy_custom';
    element('sentinel-pattern').value = 'Directo';
    element('sentinel-confidence').value = '0.93';
    element('sentinel-trigger-handoff').checked = true;

    const evalResponse = {
      event: {
        id: 'ev-xss-1',
        drone_id: 'UAV-XSS-<script>alert(1)</script>',
        decision: 'escalated_to_commander',
        threat_level: 'CRITICAL',
        risk_score: 94.5,
        latency_ms: 2.4,
        handoff_triggered: true,
        commander_trace_id: 'tr-handoff-1',
        commander_session_id: 'sess-handoff-1',
        created_at: '2026-11-30T10:05:00Z',
        goals_summary: { reason: 'Intrusión crítica <img src=x onerror=alert(1)>' },
      },
      goals_status: [
        { index: 1, goal: 'Clasificación de amenaza', status: 'BREACH', detail: 'Confianza 93%' },
        { index: 2, goal: 'Techo operativo', status: 'BREACH', detail: '178 m > 120 m' },
        { index: 3, goal: 'Proximidad a zona', status: 'BREACH', detail: '30 m' },
        { index: 4, goal: 'Cero falsas alarmas', status: 'OK', detail: 'Dron confirmado <script>alert(2)</script>' },
      ],
      commander_response: {
        trace_id: 'tr-handoff-1',
        session_id: 'sess-handoff-1',
        engine: 'langgraph',
        provider: 'deterministic',
        guardrails: { input_passed: true, output_passed: true },
        output: { summary: 'Contención iniciada.', recommended_action: 'PROPONER_GEOCERCA', priority: 'CRITICAL' },
        tools_called: ['evaluate_goal_agent', 'create_temp_geofence'],
        handoff: { direction: 'sentinel_to_commander', from_agent: 'Agente 1 · Centinela', to_agent: 'Agente 2 · Comandante' },
        telemetry_trace: { total_latency_ms: 12.0, spans: [] },
      },
    };

    globalThis.fetch = async (url) => {
      const u = String(url);
      if (u.includes('/agent/sentinel/evaluate')) {
        return { status: 200, ok: true, json: async () => ({ status: 'success', data: evalResponse }) };
      }
      if (u.includes('/agent/sentinel/events')) {
        return { status: 200, ok: true, json: async () => ({ status: 'success', data: [evalResponse.event] }) };
      }
      if (u.includes('/agent/team/overview')) {
        return { status: 200, ok: true, json: async () => ({ status: 'success', data: vm.state.teamOverview }) };
      }
      return { status: 200, ok: true, json: async () => ({ status: 'success', data: {} }) };
    };

    await vm.evaluateWithSentinel();

    const evalDump = JSON.stringify(element('sentinel-eval-result').children);
    assert.match(evalDump, /CRITICAL/);
    assert.match(evalDump, /94\.5/);
    assert.match(evalDump, /2\.4 ms/);
    assert.match(evalDump, /Ver respuesta del Agente 2 →/);
    const goalRows = JSON.stringify(element('sentinel-eval-result')).match(/agent-goal-row/g) || [];
    assert.equal(goalRows.length, 4);
    assert.match(evalDump, /<script>alert\(2\)<\/script>/);
    assert.equal(element('sentinel-events-list').children.length, 1);
    assert.ok(element('team-handoffs-list').children.length >= 1);

    // 5. renderMessages() muestra insignia Handoff y chip de consulta a Agente 1 sin innerHTML
    vm.renderMessages();
    const agentBubble = element('agent-ws-messages').children.find(b =>
      b.children?.some(c => c.className === 'agent-handoff-badge')
    );
    assert.ok(agentBubble, 'Burbuja escalada debe incluir .agent-handoff-badge');
    const handoffBadge = agentBubble.children.find(c => c.className === 'agent-handoff-badge');
    assert.match(handoffBadge.textContent, /🔗 Escalado desde Agente 1 \(Centinela\)/);

    const sentinelToolChip = agentBubble.children.find(c =>
      c.className === 'agent-tool-strip'
    )?.children.find(ch => ch.className?.includes('sentinel-call'));
    assert.ok(sentinelToolChip, 'Debe resaltar consulta de Agente 2 hacia Agente 1');
    assert.match(sentinelToolChip.textContent, /🛡️ Consulta a Agente 1 \(Centinela\)/);
  } finally {
    Toast.show = savedToastShow;
    globalThis.document.createElement = savedCreateEl;
    globalThis.fetch = savedFetch;
  }
});
