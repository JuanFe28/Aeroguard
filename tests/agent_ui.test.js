import test from 'node:test';
import assert from 'node:assert/strict';

globalThis.window = {
  addEventListener: () => {},
  removeEventListener: () => {},
  location: { hash: '#/dashboard' },
};
globalThis.localStorage = { getItem: () => null, setItem: () => {}, removeItem: () => {} };

const elements = new Map();
function element(id) {
  if (!elements.has(id)) {
    elements.set(id, {
      id,
      hidden: true,
      textContent: '',
      className: '',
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
  createElement: type => ({ type, textContent: '' }),
  querySelectorAll: () => [],
};

const { DashboardViewModel } = await import('../frontend/src/viewmodels/dashboard.viewmodel.js');
const { AgentWorkspaceViewModel } = await import('../frontend/src/viewmodels/agent.viewmodel.js');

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
