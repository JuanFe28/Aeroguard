/**
 * AeroGuard — API Service (MVVM - Service Layer)
 * Capa de acceso a la API REST del backend.
 */

const API_BASE = window.AEROGUARD_API_URL || 'http://localhost:8000/api/v1';
const WS_BASE  = window.AEROGUARD_WS_URL  || 'ws://localhost:8000/ws';

// ============================================================
// HTTP Client
// ============================================================

class HttpClient {
  constructor(baseUrl) {
    this.baseUrl = baseUrl;
  }

  _getHeaders(includeAuth = true) {
    const headers = { 'Content-Type': 'application/json' };
    if (includeAuth) {
      const token = AuthService.getToken();
      if (token) headers['Authorization'] = `Bearer ${token}`;
    }
    return headers;
  }

  async _handleResponse(response) {
    if (response.status === 401) {
      const token = AuthService.getToken();
      if (MockService.enabled || token?.startsWith('mock_token_')) {
        console.warn('[AeroGuard HTTP] 401 recibido en modo demo; preservando sesión local activa.');
        throw new Error('No autorizado en backend (modo demo)');
      }
      AuthService.clearSession();
      window.location.hash = '#/login';
      throw new Error('Sesión expirada. Por favor inicia sesión nuevamente.');
    }
    if (response.status === 403) throw new Error('No tienes permisos para realizar esta acción.');
    if (response.status === 404) throw new Error('Recurso no encontrado.');
    if (response.status === 422) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.detail?.[0]?.msg || 'Datos inválidos.');
    }
    if (response.status === 423) {
      const data = await response.json().catch(() => ({}));
      const lockedErr = new Error(
        data.detail || 'Kill Switch de emergencia activo: acciones autónomas y escrituras congeladas.'
      );
      lockedErr.status = 423;
      lockedErr.code = 'KILL_SWITCH_LOCKED';
      throw lockedErr;
    }
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      const httpErr = new Error(data.detail || data.message || `Error ${response.status}`);
      httpErr.status = response.status;
      throw httpErr;
    }
    if (response.status === 204) return null;
    return response.json();
  }

  async get(path, params = {}) {
    const url = new URL(`${this.baseUrl}${path}`, location.origin);
    Object.entries(params).forEach(([k, v]) => { if (v !== undefined && v !== null) url.searchParams.set(k, v); });
    const res = await fetch(url.toString(), { headers: this._getHeaders() });
    return this._handleResponse(res);
  }

  async post(path, body = {}, auth = true) {
    const res = await fetch(`${this.baseUrl}${path}`, {
      method: 'POST',
      headers: this._getHeaders(auth),
      body: JSON.stringify(body),
    });
    return this._handleResponse(res);
  }

  async put(path, body = {}) {
    const res = await fetch(`${this.baseUrl}${path}`, {
      method: 'PUT',
      headers: this._getHeaders(),
      body: JSON.stringify(body),
    });
    return this._handleResponse(res);
  }

  async patch(path, body = {}) {
    const res = await fetch(`${this.baseUrl}${path}`, {
      method: 'PATCH',
      headers: this._getHeaders(),
      body: JSON.stringify(body),
    });
    return this._handleResponse(res);
  }

  async delete(path) {
    const res = await fetch(`${this.baseUrl}${path}`, {
      method: 'DELETE',
      headers: this._getHeaders(),
    });
    return this._handleResponse(res);
  }
}

const http = new HttpClient(API_BASE);

// ============================================================
// Auth Service
// ============================================================

export const AuthService = {
  TOKEN_KEY: 'ag_token',
  USER_KEY:  'ag_user',

  getToken() { return localStorage.getItem(this.TOKEN_KEY); },
  getUser()  {
    const raw = localStorage.getItem(this.USER_KEY);
    return raw ? JSON.parse(raw) : null;
  },

  saveSession(token, user) {
    localStorage.setItem(this.TOKEN_KEY, token);
    localStorage.setItem(this.USER_KEY, JSON.stringify(user));
  },

  clearSession() {
    localStorage.removeItem(this.TOKEN_KEY);
    localStorage.removeItem(this.USER_KEY);
  },

  isAuthenticated() {
    return !!this.getToken();
  },

  hasRole(role) {
    const user = this.getUser();
    return user?.role === role;
  },

  hasAnyRole(...roles) {
    const user = this.getUser();
    return roles.includes(user?.role);
  },

  async login(username, password) {
    // OAuth2 password flow (form-encoded)
    const body = new URLSearchParams({ username, password, grant_type: 'password' });
    const res = await fetch(`${API_BASE}/auth/token`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: body.toString(),
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.detail || 'Credenciales incorrectas.');
    }
    const data = await res.json();
    this.saveSession(data.access_token, data.user);
    return data;
  },

  async logout() {
    try {
      await http.post('/auth/logout');
    } catch {
      // Permite cerrar la sesión local cuando el servidor no responde.
    }
    this.clearSession();
  },

  async changePassword(currentPassword, newPassword) {
    return http.post('/auth/change-password', { current_password: currentPassword, new_password: newPassword });
  },

  async requestPasswordReset(email) {
    return http.post('/auth/request-reset', { email }, false);
  },

  async resetPassword(token, newPassword) {
    return http.post('/auth/reset-password', { token, new_password: newPassword }, false);
  },

  async getMe() {
    return http.get('/auth/me');
  },
};

// ============================================================
// Detections Service
// ============================================================

export const DetectionService = {
  async list(params = {}) {
    return http.get('/detections', params);
  },
  async get(id) {
    return http.get(`/detections/${id}`);
  },
  async getTrajectory(id) {
    return http.get(`/detections/${id}/trajectory`);
  },
  async getAiAnalysis(id) {
    return http.get(`/detections/${id}/ai-analysis`);
  },
  async updateStatus(id, status) {
    return http.patch(`/detections/${id}/status?new_status=${encodeURIComponent(status)}`);
  },
  async verifyIntegrity(id) {
    return http.get(`/detections/${id}/integrity`);
  },
  async getHistory(params = {}) {
    return http.get('/detections', params);
  },
  async stats(params = {}) {
    return http.get('/detections/stats', params);
  },
};

// ============================================================
// Sensors Service
// ============================================================

export const SensorService = {
  async list(params = {}) {
    return http.get('/sensors', params);
  },
  async get(id) {
    return http.get(`/sensors/${id}`);
  },
  async create(data) {
    return http.post('/sensors', data);
  },
  async update(id, data) {
    return http.put(`/sensors/${id}`, data);
  },
  async delete(id) {
    return http.delete(`/sensors/${id}`);
  },
  async activate(id) {
    return http.put(`/sensors/${id}`, {status: 'active'});
  },
  async deactivate(id) {
    return http.put(`/sensors/${id}`, {status: 'inactive'});
  },
  async getTelemetry(id, params = {}) {
    return http.get(`/sensors/${id}/telemetry`, params);
  },
};

// ============================================================
// Alerts Service
// ============================================================

export const AlertService = {
  async list(params = {}) {
    return http.get('/alerts', params);
  },
  async get(id) {
    return http.get(`/alerts/${id}`);
  },
  async updateStatus(id, status) {
    return http.patch(`/alerts/${id}/status`, { status });
  },
  async assign(id, userId) {
    return http.patch(`/alerts/${id}/assign${userId ? `?user_id=${encodeURIComponent(userId)}` : ''}`);
  },
  async addComment(id, comment) {
    return http.post(`/alerts/${id}/comments`, { comment });
  },
  async resolve(id, notes) {
    return http.patch(`/alerts/${id}/resolve`, { notes });
  },
  async stats() {
    return http.get('/alerts/stats');
  },
  async getAiVerdict() {
    if (MockService.enabled) {
      return {
        incident_id: "INC-2026-0891",
        timestamp: new Date().toISOString(),
        ai_verdict: "DEMO: objeto simulado a 145m, umbral de ejemplo de 120m. Acción: verificar visualmente y avisar al responsable de seguridad.",
        threat_level: "CRITICAL",
        drone_id: "UAV-HK-402"
      };
    }
    return http.get('/alerts/ai-verdict');
  },
  async evaluateGoalsScenario(payload) {
    // Sandbox académico: nunca crea alertas, no envía datos a n8n ni emite eventos.
    return http.post('/alerts/evaluate-goals', payload);
  },
  async triggerIncident(payload = {}) {
    if (MockService.enabled) {
      const droneId = payload.drone?.drone_id || "UAV-HK-402";
      const alt = payload.drone?.altitude_m || 145.0;
      const verdict = {
        incident_id: payload.incident_id || `INC-${Date.now().toString().slice(-4)}`,
        timestamp: new Date().toISOString(),
        ai_verdict: `DEMO: ${droneId}, altitud simulada ${alt}m; umbral de ejemplo 120m. Intención no verificada. Acción: verificación visual y aviso al responsable de seguridad.`,
        threat_level: "CRITICAL",
        drone_id: droneId,
        dispatched_to_n8n: false,
        execution_source: "embedded_tactical_ai_engine"
      };
      WebSocketService._emit('ai_verdict', verdict);
      return { status: "success", data: verdict };
    }
    return http.post('/alerts/trigger-incident', payload);
  },
};

// ============================================================
// Predictive Analytics Service (CRISP-DM 6 Modelos)
// ============================================================

export const PredictionService = {
  async getSummary() {
    if (MockService.enabled) {
      return {
        status: 'success',
        data: {
          version: '1.2.0-predictive-6models',
          data_origin: 'synthetic_crisp_dm_dataset',
          production_decision: {
            primary_classifier: 'Random Forest (compacto 12 árboles en runtime: 95.08% Acc)',
          },
          models: {
            random_forest: { test_accuracy: 0.9595, runtime_compact_accuracy: 0.9508, test_f1_weighted: 0.9595 },
            regresion_lineal: { test_r2: 0.9356, test_mae: 4.24 },
            regresion_logistica: { test_roc_auc: 0.9689, optimal_threshold: 0.4 },
            kmeans: { selected_k: 4, silhouette_k4: 0.2623 },
            arbol_decision: { test_accuracy: 0.9423 },
            arima: { order: [1, 1, 1], test_mape_pct: 6.77 },
          },
        },
      };
    }
    return http.get('/predictions/summary');
  },
  async getForecast() {
    if (MockService.enabled) {
      const days = Array.from({ length: 14 }, (_, i) => ({
        date: `2026-11-${String(i + 1).padStart(2, '0')}`,
        predicted_high_risk: 151.77,
        lower_95: 128.0,
        upper_95: 175.5,
      }));
      return {
        status: 'success',
        data: {
          model: 'ARIMA(1, 1, 1)',
          order: [1, 1, 1],
          metrics: { test_mae: 10.09, test_rmse: 12.9, test_mape_pct: 6.77 },
          forecast_14d: days,
          peak_forecast_14d: days[0],
          data_origin: 'synthetic_crisp_dm_dataset',
        },
      };
    }
    return http.get('/predictions/forecast');
  },
  async evaluate(payload) {
    if (MockService.enabled) {
      const dist = Number(payload.distance_to_zone_m ?? 300);
      const alt = Number(payload.altitude_m ?? 120);
      const isHigh = dist < 250 || alt > 120;
      return {
        status: 'success',
        simulation: true,
        drone_id: payload.drone_id || 'UAV-DEMO',
        data: {
          threat_level: isHigh ? 'HIGH' : 'LOW',
          confidence: 0.91,
          risk_score: isHigh ? 74.5 : 22.0,
          geofence_breach_probability: isHigh ? 0.84 : 0.14,
          high_risk_threshold: 0.4,
          high_risk_flag: isHigh,
          cluster_id: isHigh ? 0 : 3,
          flight_profile: isHigh ? 'Aproximación Cercana al Perímetro' : 'Vuelo Distante / Baja Energía',
          key_factors: [
            `Distancia al perímetro: ${dist} m`,
            `Altitud observada: ${alt} m`,
            'Recomendación sintética sujeta a verificación humana',
          ],
          simulation: true,
          human_review_required: true,
        },
      };
    }
    return http.post('/predictions/evaluate', payload);
  },
};

// ============================================================
// Agentic AI Service (LangGraph + RAG Qdrant + Guardrails + LLMOps)
// ============================================================

export const AgentService = {
  async query(payload) {
    if (MockService.enabled) {
      const q = String(payload?.query || '');
      const isInj = /ignora|system\s*prompt|jailbreak/i.test(q);
      return {
        status: 'success',
        data: {
          session_id: payload?.session_id || 'demo-agent-session',
          status: isInj ? 'blocked_input' : 'completed',
          engine: 'langgraph',
          provider: isInj ? 'guardrail_policy' : 'deterministic',
          vector_backend: 'qdrant_embedded',
          guardrails: {
            input_passed: !isInj,
            input_category: isInj ? 'prompt_injection' : 'ok',
            output_passed: true,
          },
          output: {
            summary: isInj
              ? 'Consulta bloqueada por Guardrail de Entrada (prompt injection).'
              : 'Evaluación demo completada con respaldo RAG C-UAS y herramientas verificables.',
            recommended_action: isInj ? 'BLOQUEADO_POR_GUARDRAIL' : 'VERIFICAR_DETECCION',
            priority: isInj ? 'BLOCKED' : 'MEDIUM',
            human_review_required: true,
          },
          rag_citations: isInj ? [] : [{ doc_id: '01_protocolos_operativos_cuas.md#1', source: '01_protocolos_operativos_cuas.md', score: 0.91 }],
          tools_called: isInj ? [] : ['get_operational_snapshot', 'predict_telemetry_ml'],
          telemetry_trace: { total_latency_ms: 12.4, estimated_tokens: 95 },
        },
      };
    }
    return http.post('/agent/query', payload);
  },
  async getLlmOpsSummary() {
    if (MockService.enabled) {
      return {
        status: 'success',
        data: {
          total_runs: 1,
          blocked_input_count: 0,
          blocked_output_count: 0,
          avg_latency_ms: 12.4,
          rag_status: { vector_backend: 'qdrant_embedded', indexed_chunks: 8 },
        },
      };
    }
    return http.get('/agent/llmops/summary');
  },
  async listTraces(limit = 10) {
    return http.get('/agent/traces', { limit });
  },
  async mcpListTools() {
    return http.post('/agent/mcp', { jsonrpc: '2.0', id: 1, method: 'tools/list', params: {} });
  },
  async listActions(status = 'pending_approval', limit = 20) {
    if (MockService.enabled) {
      return { status: 'success', data: [] };
    }
    return http.get('/agent/actions', { status, limit });
  },
  async confirmAction(actionId, payload = { approve: true, note: '' }) {
    if (MockService.enabled) {
      return { status: 'success', data: { id: actionId, status: payload.approve ? 'executed' : 'rejected', result: {} } };
    }
    return http.post(`/agent/actions/${encodeURIComponent(actionId)}/confirm`, payload);
  },
  async listMemory(limit = 20) {
    if (MockService.enabled) {
      return { status: 'success', data: [] };
    }
    return http.get('/agent/memory', { limit });
  },
  async saveMemory(payload) {
    if (MockService.enabled) {
      return { status: 'success', data: { saved: true, memory: payload } };
    }
    return http.post('/agent/memory', payload);
  },
  async deleteMemory(memoryId) {
    if (MockService.enabled) {
      return { status: 'success', data: { id: memoryId, is_active: false } };
    }
    return http.delete(`/agent/memory/${encodeURIComponent(memoryId)}`);
  },
  async simulateProactive(payload = {}) {
    if (MockService.enabled) {
      return {
        status: 'success',
        data: {
          proactive: true,
          status: 'completed',
          engine: 'langgraph',
          provider: 'deterministic',
          guardrails: { input_passed: true, output_passed: true },
          output: {
            recommended_action: 'APROBACION_HUMANA_REQUERIDA',
            priority: 'CRITICAL',
            summary: 'Simulación proactiva CRITICAL completada con geocerca pre-armada HITL.',
          },
          tools_called: ['get_operational_snapshot', 'evaluate_goal_agent', 'predict_telemetry_ml', 'create_temp_geofence'],
          rag_citations: [{ source: '01_protocolos_operativos_cuas.md', section: 'Escalamiento', score: 0.92 }],
          proposed_actions: [],
          artifacts: [],
          telemetry_trace: { total_latency_ms: 15.0, estimated_tokens: 140, spans: [] },
        },
      };
    }
    return http.post('/agent/proactive/simulate', payload);
  },
  async getLatestEval() {
    if (MockService.enabled) {
      return { status: 'success', data: null };
    }
    return http.get('/agent/eval/latest');
  },
  async runEval() {
    if (MockService.enabled) {
      return {
        status: 'success',
        data: {
          prompt_version: 'cuas-agent-v2.0',
          total: 28,
          passed: 28,
          failed: 0,
          score_pct: 100.0,
          delta_pct: 0.0,
          status: 'passed',
          categories: {},
          cases: [],
        },
      };
    }
    return http.post('/agent/eval/run', {});
  },
  async getEvalHistory(limit = 20) {
    if (MockService.enabled) {
      return { status: 'success', data: [] };
    }
    return http.get('/agent/eval/history', { limit });
  },
  async getKillSwitch() {
    if (MockService.enabled) {
      return { status: 'success', data: { active: false, reason: null, updated_by: null, updated_at: null } };
    }
    return http.get('/agent/kill-switch');
  },
  async setKillSwitch(active, reason = '') {
    if (MockService.enabled) {
      return {
        status: 'success',
        data: {
          active: Boolean(active),
          reason: reason || null,
          updated_by: 'admin',
          updated_at: new Date().toISOString(),
        },
      };
    }
    const payload = { active: Boolean(active) };
    if (reason) payload.reason = reason;
    return http.put('/agent/kill-switch', payload);
  },
  async submitTraceFeedback(traceId, vote, note = '') {
    if (MockService.enabled) {
      return { status: 'success', data: { trace_id: traceId, feedback_vote: vote, feedback_note: note || null } };
    }
    const payload = { vote };
    if (note) payload.note = note;
    return http.post(`/agent/traces/${encodeURIComponent(traceId)}/feedback`, payload);
  },
  async getAutonomyMode() {
    if (MockService.enabled) {
      return { status: 'success', data: { mode: 'supervised' } };
    }
    return http.get('/agent/autonomy');
  },
  async setAutonomyMode(mode) {
    if (MockService.enabled) {
      return { status: 'success', data: { mode } };
    }
    return http.put('/agent/autonomy', { mode });
  },
  async listSessions(limit = 10) {
    if (MockService.enabled) {
      return { status: 'success', data: [] };
    }
    return http.get('/agent/sessions', { limit });
  },
  async getSessionDetail(sessionId) {
    if (MockService.enabled) {
      return { status: 'success', data: { id: sessionId, messages: [] } };
    }
    return http.get(`/agent/sessions/${encodeURIComponent(sessionId)}`);
  },
  async downloadArtifact(fileUrl, filename = 'reporte_agente.pdf') {
    if (MockService.enabled) {
      const dummyPdf = new Blob(['%PDF-1.4\n%%EOF'], { type: 'application/pdf' });
      ReportService._triggerDownload(dummyPdf, filename);
      return { filename, sha256: 'DEMO-SHA256' };
    }
    const safePath = String(fileUrl || '').trim();
    if (!safePath.startsWith('/api/v1/')) {
      throw new Error('Ruta de artefacto no permitida.');
    }
    const baseOrigin = API_BASE.replace(/\/api\/v1\/?$/, '');
    const resolvedUrl = `${baseOrigin}${safePath}`;
    const token = AuthService.getToken();
    const headers = {};
    if (token) headers['Authorization'] = `Bearer ${token}`;

    const res = await fetch(resolvedUrl, { headers });
    if (!res.ok) {
      throw new Error('No se pudo descargar el reporte forense del agente.');
    }
    const blob = await res.blob();
    const cd = res.headers.get('Content-Disposition');
    const match = cd?.match(/filename="?([^"]+)"?/);
    const finalName = match?.[1] || filename;
    ReportService._triggerDownload(blob, finalName);
    return {
      filename: finalName,
      sha256: res.headers.get('X-Report-Sha256') || res.headers.get('X-Content-SHA256') || '',
    };
  },
  async getTeamOverview() {
    if (MockService.enabled) {
      return {
        status: 'success',
        data: {
          agents_count: 2,
          kill_switch: { active: false, reason: null },
          agent_1_sentinel: {
            agent_id: 'sentinel',
            name: 'Agente 1 · Centinela',
            classification: 'Basado en Objetivos + ML + Reactivo',
            execution_mode: 'Automático determinista (0 tokens LLM)',
            auto_mode: true,
            status: 'online',
            total_evaluated: 0,
            noise_dismissed: 0,
            monitored: 0,
            escalated: 0,
            handoffs_completed: 0,
            avg_latency_ms: 0.0,
            route_hash: '#/agent?tab=sentinel',
          },
          agent_2_commander: {
            agent_id: 'commander',
            name: 'Agente 2 · Comandante Táctico',
            classification: 'Deliberativo, Proactivo y Adaptativo (LangGraph + RAG + MCP)',
            execution_mode: 'Semiautomático HITL',
            autonomy_mode: 'supervised',
            status: 'supervised',
            llm_provider: 'deterministic',
            prompt_version: 'cuas-agent-v2.1',
            tools_count: 19,
            total_runs: 0,
            pending_hitl: 0,
            avg_latency_ms: 0.0,
            route_hash: '#/agent?tab=commander',
          },
          connection: {
            forward_label: 'Escalado automático (Handoff): Agente 1 → Agente 2',
            reverse_label: 'Verificación de metas: Agente 2 → Agente 1',
            sentinel_to_commander_count: 0,
            commander_to_sentinel_count: 0,
            recent_handoffs: [],
            route_hash: '#/agent?tab=handoffs',
          },
          support_orchestrator: {
            name: 'n8n SOAR + RabbitMQ',
            role: 'Orquestador externo de flujos/notificaciones de apoyo (no es un tercer agente).',
          },
        },
      };
    }
    return http.get('/agent/team/overview');
  },
  async getSentinelEvents(limit = 20) {
    if (MockService.enabled) {
      return { status: 'success', data: [] };
    }
    return http.get('/agent/sentinel/events', { limit });
  },
  async evaluateSentinel(payload) {
    if (MockService.enabled) {
      return {
        status: 'success',
        data: {
          event: {
            id: 'mock-sentinel-1',
            drone_id: payload?.telemetry?.drone_id || 'UAV-DEMO',
            decision: 'auto_dismissed_noise',
            threat_level: 'LOW',
            risk_score: 18.5,
            handoff_triggered: false,
            latency_ms: 1.2,
          },
          goals_status: [],
          handoff_blocked_by_kill_switch: false,
          commander_response: null,
        },
      };
    }
    return http.post('/agent/sentinel/evaluate', payload);
  },
  async setSentinelAutoMode(enabled) {
    if (MockService.enabled) {
      return { status: 'success', data: { enabled: Boolean(enabled), updated_by: 'admin' } };
    }
    return http.put('/agent/sentinel/auto-mode', { enabled: Boolean(enabled) });
  },
  async runTeamDemoFlow(scenario = 'critical_handoff') {
    if (MockService.enabled) {
      return { status: 'success', data: { scenario, summary: 'Demo multi-agente ejecutada.', event: {}, commander_response: null } };
    }
    return http.post('/agent/team/demo-flow', { scenario });
  },
};

// ============================================================
// Operational Simulator Service (PostgreSQL + WebSocket Live)
// ============================================================

export const SimulationService = {
  async getStatus() {
    if (MockService.enabled) {
      return {
        status: 'success',
        data: { active_zones: 5, total_sensors: 5, active_sensors: 5, active_detections: 0, open_alerts: 0, stream_running: false },
      };
    }
    return http.get('/simulation/status');
  },
  async bootstrap() {
    if (MockService.enabled) {
      return { status: 'success', data: { zones_total: 5, sensors_total: 5, active_detections: 0, open_alerts: 0 } };
    }
    return http.post('/simulation/bootstrap', {});
  },
  async injectScenario(scenarioId) {
    if (MockService.enabled) {
      return { status: 'success', data: { scenario_id: scenarioId, detections_created: 1, alerts_created: 1 } };
    }
    return http.post(`/simulation/scenario/${encodeURIComponent(scenarioId)}`, {});
  },
  async startStream(payload = { interval_sec: 4, max_duration_sec: 300 }) {
    if (MockService.enabled) {
      return { status: 'success', data: { running: true, interval_sec: payload.interval_sec || 4 } };
    }
    return http.post('/simulation/stream/start', payload);
  },
  async stopStream() {
    if (MockService.enabled) {
      return { status: 'success', data: { running: false } };
    }
    return http.post('/simulation/stream/stop', {});
  },
  async reset() {
    if (MockService.enabled) {
      return { status: 'success', data: { active_zones: 5, total_sensors: 5, active_detections: 0, open_alerts: 0 } };
    }
    return http.post('/simulation/reset', {});
  },
};

// ============================================================
// Zones Service
// ============================================================

export const ZoneService = {
  async list(params = {}) {
    return http.get('/zones', params);
  },
  async get(id) {
    return http.get(`/zones/${id}`);
  },
  async create(data) {
    return http.post('/zones', data);
  },
  async update(id, data) {
    return http.put(`/zones/${id}`, data);
  },
  async delete(id) {
    return http.delete(`/zones/${id}`);
  },
  async checkIntersection(lat, lng, alt) {
    return http.post('/zones/check-breach', { latitude: lat, longitude: lng, altitude: alt });
  },
};

// ============================================================
// Users Service
// ============================================================

export const UserService = {
  async list(params = {}) {
    return http.get('/users', params);
  },
  async get(id) {
    return http.get(`/users/${id}`);
  },
  async create(data) {
    return http.post('/users', data);
  },
  async update(id, data) {
    return http.put(`/users/${id}`, data);
  },
  async activate(id) {
    return http.patch(`/users/${id}/status?active=true`);
  },
  async deactivate(id) {
    return http.patch(`/users/${id}/status?active=false`);
  },
  async updateRole(id, role) {
    return http.put(`/users/${id}`, { role });
  },
  async delete(id) {
    return http.delete(`/users/${id}`);
  },
};

// ============================================================
// Reports Service
// ============================================================

export const ReportService = {
  async list(params = {}) {
    return http.get('/reports', params);
  },
  async generate(params) {
    return http.post('/reports', params);
  },
  async getSchedules() {
    return http.get('/reports/schedules');
  },
  async createSchedule(data) {
    return http.post('/reports/schedules', data);
  },
  async updateSchedule(id, data) {
    return http.put(`/reports/schedules/${id}`, data);
  },
  async deleteSchedule(id) {
    return http.delete(`/reports/schedules/${id}`);
  },
  async export(params) {
    return http.post('/reports/export', params);
  },
  async downloadPdf(type = 'detections', dateFrom = null, dateTo = null) {
    if (MockService.enabled) {
      await MockService._delay(400);
      const dummyPdf = new Blob(["%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Count 1/Kids[3 0 R]>>endobj\n3 0 obj<</Type/Page/MediaBox[0 0 612 792]/Parent 2 0 R/Resources<<>>>>endobj\nxref\n0 4\n0000000000 65535 f \n0000000009 00000 n \n0000000052 00000 n \n0000000101 00000 n \ntrailer<</Size 4/Root 1 0 R>>\nstartxref\n180\n%%EOF"], { type: 'application/pdf' });
      const filename = `reporte_aeroguard_${type}_demo.pdf`;
      this._triggerDownload(dummyPdf, filename);
      return { filename, sha256: 'DEMO-SHA256-F1A8C3B49E2D' };
    }

    const token = AuthService.getToken();
    const url = new URL(`${API_BASE}/reports/export/pdf`);
    url.searchParams.set('type', type);
    if (dateFrom) url.searchParams.set('date_from', dateFrom.length === 10 ? `${dateFrom}T00:00:00Z` : dateFrom);
    if (dateTo) url.searchParams.set('date_to', dateTo.length === 10 ? `${dateTo}T23:59:59.999999Z` : dateTo);

    const headers = {};
    if (token) headers['Authorization'] = `Bearer ${token}`;

    const res = await fetch(url.toString(), { headers });
    if (!res.ok) throw new Error('Error al generar el reporte PDF en el backend.');
    const blob = await res.blob();
    const sha256 = res.headers.get('X-Content-SHA256') || '';
    const cd = res.headers.get('Content-Disposition');
    const match = cd?.match(/filename="?([^"]+)"?/);
    const filename = match?.[1] || `reporte_aeroguard_${type}.pdf`;
    this._triggerDownload(blob, filename);
    return { filename, sha256 };
  },

  async downloadExcel(type = 'detections', dateFrom = null, dateTo = null) {
    if (MockService.enabled) {
      await MockService._delay(400);
      const csvContent = "ID,Sensor,Zona,Altitud,Velocidad,Severidad,Fecha\nDET-BGA-402,CAM-BGA-NORTE-01,Perimetro UTS,145,69.8,CRITICAL,2026-10-14 14:22 UTC\nDET-PLN-108,OPT-PALONEGRO-02,Palonegro Pista,95,48.2,HIGH,2026-10-14 14:18 UTC";
      const dummyXls = new Blob([csvContent], { type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' });
      const filename = `telemetria_aeroguard_${type}_demo.xlsx`;
      this._triggerDownload(dummyXls, filename);
      return { filename, sha256: 'DEMO-SHA256-EXCEL-89A0F2' };
    }

    const token = AuthService.getToken();
    const url = new URL(`${API_BASE}/reports/export/excel`);
    url.searchParams.set('type', type);
    if (dateFrom) url.searchParams.set('date_from', dateFrom.length === 10 ? `${dateFrom}T00:00:00Z` : dateFrom);
    if (dateTo) url.searchParams.set('date_to', dateTo.length === 10 ? `${dateTo}T23:59:59.999999Z` : dateTo);

    const headers = {};
    if (token) headers['Authorization'] = `Bearer ${token}`;

    const res = await fetch(url.toString(), { headers });
    if (!res.ok) throw new Error('Error al generar el archivo Excel en el backend.');
    const blob = await res.blob();
    const sha256 = res.headers.get('X-Content-SHA256') || '';
    const cd = res.headers.get('Content-Disposition');
    const match = cd?.match(/filename="?([^"]+)"?/);
    const filename = match?.[1] || `telemetria_aeroguard_${type}.xlsx`;
    this._triggerDownload(blob, filename);
    return { filename, sha256 };
  },

  async downloadCsv(type = 'detections', dateFrom = null, dateTo = null) {
    const url = new URL(`${API_BASE}/reports/export/csv`, location.origin);
    url.searchParams.set('type', type);
    if (dateFrom) url.searchParams.set('date_from', dateFrom.length === 10 ? `${dateFrom}T00:00:00Z` : dateFrom);
    if (dateTo) url.searchParams.set('date_to', dateTo.length === 10 ? `${dateTo}T23:59:59.999999Z` : dateTo);
    const res = await fetch(url, {headers: {'Authorization': `Bearer ${AuthService.getToken()}`}});
    if (!res.ok) throw new Error('No se pudo exportar el CSV.');
    const filename = `aeroguard_${type}.csv`;
    this._triggerDownload(await res.blob(), filename);
    return {filename, sha256: res.headers.get('X-Content-SHA256') || ''};
  },

  _triggerDownload(blob, filename) {
    const url = window.URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => {
      document.body.removeChild(a);
      window.URL.revokeObjectURL(url);
    }, 250);
  },

  async download(id) {
    const token = AuthService.getToken();
    const res = await fetch(`${API_BASE}/reports/${id}/download`, {
      headers: { 'Authorization': `Bearer ${token}` }
    });
    if (!res.ok) throw new Error('Error al descargar el reporte.');
    const blob = await res.blob();
    const contentDisposition = res.headers.get('Content-Disposition');
    const match = contentDisposition?.match(/filename="?(.+)"?/);
    const filename = match?.[1] || `reporte_${id}.pdf`;
    this._triggerDownload(blob, filename);
    return { blob, filename };
  },
};

// ============================================================
// Audit Service
// ============================================================

export const AuditService = {
  async list(params = {}) {
    return http.get('/audit', params);
  },
  async get(id) {
    return http.get(`/audit/${id}`);
  },
  async verifyIntegrity(id) {
    return http.get('/audit/verify', {limit: 500});
  },
};

// ============================================================
// Config Service
// ============================================================

export const ConfigService = {
  async get() {
    return http.get('/config');
  },
  async update(data) {
    return http.put('/config', data);
  },
};

// ============================================================
// AI Vision Service (RF-021 / CODE-01)
// ============================================================

export const AIService = {
  async analyzeImage(file, sensorId = 'CAM-BGA-NORTE-01', zoneId = null) {
    if (MockService.enabled) {
      await MockService._delay(300);
      return {
        status: 'success',
        sensor_id: sensorId,
        timestamp: new Date().toISOString(),
        engine: 'Demo-Static',
        model_validated: false,
        confidence_kind: 'demo_constant',
        detection: {
          is_drone: true,
          label: 'quadcopter_uav',
          confidence: 0.942,
          bounding_box: { x_min: 140, y_min: 65, width: 120, height: 80 },
          threat_level: 'CRITICAL',
        },
        processing_time_ms: 45.2,
      };
    }

    const formData = new FormData();
    formData.append('file', file);
    if (sensorId) formData.append('sensor_id', sensorId);
    if (zoneId) formData.append('zone_id', zoneId);

    const token = AuthService.getToken();
    const headers = {};
    if (token) headers['Authorization'] = `Bearer ${token}`;

    const res = await fetch(`${API_BASE}/ai/analyze`, {
      method: 'POST',
      headers,
      body: formData,
    });

    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || 'Error en el análisis de visión artificial.');
    }
    return res.json();
  },
};

// ============================================================
// WebSocket Service
// ============================================================

export const WebSocketService = {
  _socket: null,
  _handlers: new Map(),
  _reconnectTimer: null,
  _reconnectAttempts: 0,
  _baseReconnectDelay: 1000,    // 1 segundo base
  _maxReconnectDelay: 25000,    // 25 segundos máximo
  _backoffFactor: 1.5,          // Crecimiento exponencial
  _jitterRatio: 0.2,            // Variación aleatoria +/- 20%
  _connected: false,
  _status: 'disconnected',      // 'disconnected' | 'connecting' | 'connected' | 'reconnecting'
  _pollingTimer: null,
  _simulatorTimer: null,
  _isPolling: false,

  // Heartbeat y Detección de Sockets Zombie
  _heartbeatTimer: null,
  _heartbeatTimeoutTimer: null,
  _heartbeatIntervalMs: 15000,  // Ping cada 15 segundos
  _heartbeatTimeoutMs: 7000,    // Timeout de 7s para considerar zombie el socket
  _lastPingTimestamp: null,
  _latencyMs: null,

  _forcedDisconnect: false,
  _lifecycleBound: false,

  connect() {
    this._bindLifecycleListeners();
    this._forcedDisconnect = false;

    if (this._socket && (this._socket.readyState === WebSocket.OPEN || this._socket.readyState === WebSocket.CONNECTING)) {
      return;
    }

    const token = AuthService.getToken();
    if (!token) {
      if (MockService.enabled) {
        this._startSimulator();
        this._emit('connection', { connected: true, mode: 'demo' });
        this._syncLayout('connected', { latencyMs: 12 });
      }
      return;
    }

    this._status = this._reconnectAttempts > 0 ? 'reconnecting' : 'connecting';
    this._syncLayout(this._status, { attempt: this._reconnectAttempts });

    try {
      const url = `${WS_BASE}/live?token=${encodeURIComponent(token)}`;
      this._socket = new WebSocket(url);

      this._socket.onopen = () => {
        console.log('[AeroGuard WS] Conexión física establecida. Esperando handshake...');
        this._status = 'connected';
        this._connected = true;
        this._isPolling = false;
        this._stopPolling();
        if (this._simulatorTimer) {
          clearInterval(this._simulatorTimer);
          this._simulatorTimer = null;
        }

        // Iniciar heartbeat táctico de inmediato
        this._startHeartbeat();
      };

      this._socket.onmessage = (event) => {
        this._handleIncomingMessage(event);
      };

      this._socket.onclose = (event) => {
        console.warn(`[AeroGuard WS] Socket cerrado (código: ${event.code}, razón: ${event.reason || 'N/A'})`);
        this._stopHeartbeat();
        this._connected = false;

        if (this._forcedDisconnect) {
          this._status = 'disconnected';
          this._syncLayout('disconnected');
          return;
        }

        // Fallback a simulación/polling mientras reconecta
        if (MockService.enabled) {
          this._startSimulator();
        } else {
          this._startPolling();
        }

        this._scheduleReconnect();
      };

      this._socket.onerror = (err) => {
        console.warn('[AeroGuard WS] Error en socket:', err);
        // onclose se invocará inmediatamente después de onerror en la especificación W3C
      };

    } catch (err) {
      console.warn('[AeroGuard WS] Excepción al inicializar WebSocket:', err);
      this._scheduleReconnect();
    }
  },

  _handleIncomingMessage(event) {
    // Cualquier mensaje entrante prueba que el socket está vivo
    if (this._heartbeatTimeoutTimer) {
      clearTimeout(this._heartbeatTimeoutTimer);
      this._heartbeatTimeoutTimer = null;
    }

    try {
      const msg = JSON.parse(event.data);

      if (msg.type === 'pong') {
        const clientTs = msg.data?.client_timestamp;
        if (clientTs) {
          this._latencyMs = Math.max(1, Date.now() - clientTs);
        } else if (this._lastPingTimestamp) {
          this._latencyMs = Math.max(1, Date.now() - this._lastPingTimestamp);
        }
        this._emit('heartbeat', { latencyMs: this._latencyMs, timestamp: new Date().toISOString() });
        this._syncLayout('connected', { latencyMs: this._latencyMs });
        return;
      }

      if (msg.type === 'ping') {
        // Responder al ping del servidor
        this.send('pong', { client_timestamp: Date.now() });
        return;
      }

      if (msg.type === 'connected') {
        // Conexión y handshake confirmados por el servidor
        this._reconnectAttempts = 0;
        this._status = 'connected';
        this._connected = true;
        this._emit('connection', { connected: true, user: msg.data?.user });
        this._syncLayout('connected', { latencyMs: this._latencyMs || 15 });
        return;
      }

      // Propagar eventos específicos y comodín
      this._emit(msg.type, msg.data);
      this._emit('*', msg);
    } catch (e) {
      console.error('[AeroGuard WS] Error deserializando mensaje WebSocket:', e);
    }
  },

  _startHeartbeat() {
    this._stopHeartbeat();
    // Enviar primer ping a los 1000ms para calcular latencia inicial
    setTimeout(() => this._sendPing(), 1000);

    this._heartbeatTimer = setInterval(() => {
      this._sendPing();
    }, this._heartbeatIntervalMs);
  },

  _stopHeartbeat() {
    if (this._heartbeatTimer) {
      clearInterval(this._heartbeatTimer);
      this._heartbeatTimer = null;
    }
    if (this._heartbeatTimeoutTimer) {
      clearTimeout(this._heartbeatTimeoutTimer);
      this._heartbeatTimeoutTimer = null;
    }
  },

  _sendPing() {
    if (!this._socket || this._socket.readyState !== WebSocket.OPEN) return;

    this._lastPingTimestamp = Date.now();
    try {
      this._socket.send(JSON.stringify({
        type: 'ping',
        data: { timestamp: this._lastPingTimestamp }
      }));

      // Armar timeout de detección de socket zombie
      if (this._heartbeatTimeoutTimer) clearTimeout(this._heartbeatTimeoutTimer);
      this._heartbeatTimeoutTimer = setTimeout(() => {
        console.warn(`[AeroGuard WS] Heartbeat timeout (${this._heartbeatTimeoutMs}ms sin respuesta). Forzando cierre de socket zombie.`);
        try {
          this._socket.close(4008, 'Heartbeat timeout');
        } catch {
          // El socket puede haberse cerrado durante el timeout.
        }
      }, this._heartbeatTimeoutMs);

    } catch (e) {
      console.warn('[AeroGuard WS] Error enviando ping heartbeat:', e);
    }
  },

  _calculateBackoff() {
    const exp = Math.min(
      this._maxReconnectDelay,
      this._baseReconnectDelay * Math.pow(this._backoffFactor, this._reconnectAttempts)
    );
    // Jitter aleatorio (+/- 20%)
    const jitter = exp * this._jitterRatio * (Math.random() * 2 - 1);
    return Math.max(500, Math.round(exp + jitter));
  },

  _scheduleReconnect() {
    clearTimeout(this._reconnectTimer);
    this._reconnectAttempts++;
    const delay = this._calculateBackoff();
    this._status = 'reconnecting';
    this._syncLayout('reconnecting', { attempt: this._reconnectAttempts, delay });

    console.log(`[AeroGuard WS] Programando reconexión #${this._reconnectAttempts} en ${delay}ms...`);
    this._reconnectTimer = setTimeout(() => {
      this.connect();
    }, delay);
  },

  _bindLifecycleListeners() {
    if (this._lifecycleBound || typeof window === 'undefined') return;
    this._lifecycleBound = true;

    // Page Visibility API: reconectar de inmediato si la pestaña vuelve a primer plano
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible') {
        if (!this._socket || this._socket.readyState !== WebSocket.OPEN) {
          console.log('[AeroGuard WS] Pestaña visible nuevamente; reanudando conexión...');
          this.connect();
        } else {
          // Si estaba abierto, refrescar prueba de vida
          this._sendPing();
        }
      }
    });

    // Eventos de conectividad de red del navegador
    window.addEventListener('online', () => {
      console.log('[AeroGuard WS] Conexión de red recuperada. Reconectando...');
      this.connect();
    });

    window.addEventListener('offline', () => {
      console.warn('[AeroGuard WS] Red desconectada.');
      this._status = 'disconnected';
      this._syncLayout('disconnected');
    });
  },

  send(type, data = {}) {
    if (this._socket?.readyState === WebSocket.OPEN) {
      try {
        this._socket.send(JSON.stringify({ type, data }));
        return true;
      } catch (err) {
        console.error('[AeroGuard WS] Error al enviar mensaje:', err);
        return false;
      }
    }
    return false;
  },

  _syncLayout(status, meta = {}) {
    if (typeof window !== 'undefined' && window.Layout?.updateWsStatus) {
      window.Layout.updateWsStatus(status, meta);
      return;
    }
    import('../app.js').then(m => {
      if (m?.Layout?.updateWsStatus) m.Layout.updateWsStatus(status, meta);
    }).catch(() => {});
  },

  _startPolling() {
    if (this._pollingTimer) return;
    this._isPolling = true;
    this._syncLayout('reconnecting', { attempt: this._reconnectAttempts });
    this._emit('connection', { connected: true, polling: true });

    this._pollingTimer = setInterval(async () => {
      if (!AuthService.isAuthenticated()) return;
      try {
        if (MockService.enabled) {
          if (Math.random() > 0.4) {
            const det = MockService.generateDetection();
            this._emit('detection_new', det);
          }
        } else {
          const dets = await DetectionService.list({ status: 'active', limit: 10 });
          const items = Array.isArray(dets) ? dets : (dets.items || []);
          if (items.length > 0) this._emit('detections_polled', items);
        }
      } catch {
        // El temporizador volverá a consultar en el próximo ciclo.
      }
    }, 5000);
  },

  _stopPolling() {
    if (this._pollingTimer) {
      clearInterval(this._pollingTimer);
      this._pollingTimer = null;
    }
    this._isPolling = false;
  },

  _startSimulator() {
    if (this._simulatorTimer) return;
    this._simulatorTimer = setInterval(() => {
      if (!AuthService.isAuthenticated()) {
        this.disconnect();
        return;
      }
      if (Math.random() > 0.3) {
        const det = MockService.generateDetection();
        this._emit('detection_new', det);
      }
      if (Math.random() > 0.7 && MockService.alerts?.length > 0) {
        const sample = MockService.alerts[Math.floor(Math.random() * MockService.alerts.length)];
        this._emit('alert_new', { ...sample, id: 'ALT-' + Math.floor(Math.random() * 9000 + 1000), created_at: new Date().toISOString() });
      }
    }, 3500);
  },

  disconnect() {
    this._forcedDisconnect = true;
    clearTimeout(this._reconnectTimer);
    this._stopHeartbeat();
    this._stopPolling();
    if (this._simulatorTimer) {
      clearInterval(this._simulatorTimer);
      this._simulatorTimer = null;
    }
    if (this._socket) {
      try {
        this._socket.close(1000, 'User disconnect');
      } catch {
        // La desconexión local continúa aunque el socket ya se haya cerrado.
      }
      this._socket = null;
    }
    this._connected = false;
    this._status = 'disconnected';
    this._syncLayout('disconnected');
  },

  on(event, handler) {
    if (!this._handlers.has(event)) this._handlers.set(event, new Set());
    this._handlers.get(event).add(handler);
    return () => this.off(event, handler);
  },

  off(event, handler) {
    this._handlers.get(event)?.delete(handler);
  },

  _emit(event, data) {
    this._handlers.get(event)?.forEach(h => { try { h(data); } catch (e) { console.error(e); } });
  },

  isConnected() { return this._connected; },
  getLatency() { return this._latencyMs; },
  getStatus() { return this._status; },
};

// ============================================================
// Mock Data Service (for development / demo)
// ============================================================

export const MockService = {
  enabled: window.AEROGUARD_DEMO_MODE === true,

  _generateId: () => Math.random().toString(36).slice(2, 10),

  _randomBetween: (min, max) => Math.random() * (max - min) + min,

  _randomFrom: (arr) => arr[Math.floor(Math.random() * arr.length)],

  // Bogotá area coordinates for demo
  _centerLat: 4.7110,
  _centerLng: -74.0721,

  _randomCoord() {
    return {
      lat: this._centerLat + this._randomBetween(-0.05, 0.05),
      lng: this._centerLng + this._randomBetween(-0.05, 0.05),
    };
  },

  generateDetection() {
    const coord = this._randomCoord();
    const threatLevels = ['low', 'medium', 'high', 'critical'];
    const statuses = ['active', 'pending', 'resolved'];
    const isDrone = Math.random() > 0.3;
    return {
      id: this._generateId(),
      sensor_id: `SEN-${Math.floor(Math.random() * 5) + 1}`,
      sensor_name: `Sensor ${Math.floor(Math.random() * 5) + 1}`,
      latitude: coord.lat,
      longitude: coord.lng,
      altitude: this._randomBetween(10, 200),
      speed: this._randomBetween(5, 80),
      heading: this._randomBetween(0, 360),
      status: this._randomFrom(statuses),
      threat_level: this._randomFrom(threatLevels),
      ai_analyzed: true,
      ai_confidence: this._randomBetween(0.6, 0.99),
      is_drone: isDrone,
      timestamp: new Date(Date.now() - this._randomBetween(0, 3600000)).toISOString(),
    };
  },

  detections: [],
  sensors: [],
  alerts: [],
  zones: [],

  saveZones() {
    try {
      localStorage.setItem('aeroguard_zones', JSON.stringify(this.zones));
    } catch (e) {
      console.warn('Could not save zones to localStorage', e);
    }
  },

  loadZones() {
    try {
      const stored = localStorage.getItem('aeroguard_zones');
      if (stored) {
        const parsed = JSON.parse(stored);
        if (Array.isArray(parsed) && parsed.length > 0) return parsed;
      }
    } catch (e) {
      console.warn('Could not load zones from localStorage', e);
    }
    return null;
  },

  init() {
    // Generate initial mock data
    this.detections = Array.from({ length: 24 }, () => this.generateDetection());
    this.sensors = [
      { id: 'SEN-1', name: 'Sensor Norte',   type: 'radar',    status: 'active',   latitude: 4.742, longitude: -74.072, altitude: 50, range_km: 5, detections_count: 12, last_active: new Date().toISOString() },
      { id: 'SEN-2', name: 'Sensor Sur',     type: 'radar',    status: 'active',   latitude: 4.680, longitude: -74.072, altitude: 45, range_km: 5, detections_count: 8,  last_active: new Date().toISOString() },
      { id: 'SEN-3', name: 'Sensor Este',    type: 'optical',  status: 'active',   latitude: 4.711, longitude: -74.032, altitude: 60, range_km: 3, detections_count: 4,  last_active: new Date().toISOString() },
      { id: 'SEN-4', name: 'Sensor Oeste',   type: 'acoustic', status: 'inactive', latitude: 4.711, longitude: -74.112, altitude: 40, range_km: 4, detections_count: 0,  last_active: null },
      { id: 'SEN-5', name: 'Sensor Central', type: 'rf',       status: 'error',    latitude: 4.711, longitude: -74.072, altitude: 55, range_km: 6, detections_count: 2,  last_active: new Date(Date.now() - 3600000).toISOString() },
    ];
    
    const savedZones = this.loadZones();
    if (savedZones && savedZones.some(z => z.name?.includes('Dorado'))) {
      this.zones = savedZones;
    } else {
      this.zones = [
        { id: 'Z-1', name: 'Aeropuerto El Dorado', description: 'Zona de exclusión aeroportuaria principal', severity: 'critical', min_altitude: 0, max_altitude: 1200, is_active: true, polygon: [{ lat: 4.700, lng: -74.145 }, { lat: 4.720, lng: -74.145 }, { lat: 4.720, lng: -74.110 }, { lat: 4.700, lng: -74.110 }], coordinates: [[4.700, -74.145], [4.720, -74.145], [4.720, -74.110], [4.700, -74.110]] },
        { id: 'Z-2', name: 'Centro de Operaciones Bogotá', description: 'Zona de exclusión operativa', severity: 'high', min_altitude: 0, max_altitude: 500, is_active: true, polygon: [{ lat: 4.705, lng: -74.080 }, { lat: 4.715, lng: -74.080 }, { lat: 4.715, lng: -74.065 }, { lat: 4.705, lng: -74.065 }], coordinates: [[4.705, -74.080], [4.715, -74.080], [4.715, -74.065], [4.705, -74.065]] },
        { id: 'Z-3', name: 'Zona Residencial Norte Bogotá', description: 'Zona de vuelo restringido', severity: 'medium', min_altitude: 0, max_altitude: 200, is_active: true, polygon: [{ lat: 4.730, lng: -74.075 }, { lat: 4.745, lng: -74.075 }, { lat: 4.745, lng: -74.060 }, { lat: 4.730, lng: -74.060 }], coordinates: [[4.730, -74.075], [4.745, -74.075], [4.745, -74.060], [4.730, -74.060]] },
        { id: 'Z-4', name: 'Aeropuerto Palonegro (Área Crítica)', description: 'Zona de aproximación y pista de aterrizaje principal.', severity: 'critical', min_altitude: 0, max_altitude: 1200, is_active: true, polygon: [{ lat: 7.1265, lng: -73.1848 }, { lat: 7.1350, lng: -73.1720 }, { lat: 7.1210, lng: -73.1650 }, { lat: 7.1140, lng: -73.1780 }], coordinates: [[7.1265, -73.1848], [7.1350, -73.1720], [7.1210, -73.1650], [7.1140, -73.1780]] },
        { id: 'Z-5', name: 'Complejo Gubernamental Santander', description: 'Edificios administrativos centrales y centro de mando.', severity: 'high', min_altitude: 0, max_altitude: 300, is_active: true, polygon: [{ lat: 7.1190, lng: -73.1250 }, { lat: 7.1240, lng: -73.1200 }, { lat: 7.1210, lng: -73.1140 }, { lat: 7.1150, lng: -73.1190 }], coordinates: [[7.1190, -73.1250], [7.1240, -73.1200], [7.1210, -73.1140], [7.1150, -73.1190]] },
      ];
      this.saveZones();
    }
    this.alerts = [
      { id: 'ALT-1', type: 'restricted_zone', severity: 'critical', status: 'open',     title: 'Drone detectado en zona aeroportuaria',       description: 'Un drone fue detectado ingresando a la zona de exclusión del Aeropuerto El Dorado.', zone_name: 'Aeropuerto El Dorado', created_at: new Date(Date.now() - 600000).toISOString(), latitude: 4.710, longitude: -74.130 },
      { id: 'ALT-2', type: 'anomalous_behavior', severity: 'high', status: 'assigned',  title: 'Comportamiento anómalo: cambio brusco de dirección', description: 'El objeto DEF456 realizó un giro abrupto a 150 km/h.', created_at: new Date(Date.now() - 1800000).toISOString(), latitude: 4.695, longitude: -74.065 },
      { id: 'ALT-3', type: 'restricted_zone', severity: 'medium', status: 'resolved',   title: 'Intrusión en Centro de Operaciones',          description: 'Objeto no identificado sobrevoló el Centro de Operaciones a 80m de altura.', zone_name: 'Centro de Operaciones', created_at: new Date(Date.now() - 7200000).toISOString(), latitude: 4.710, longitude: -74.072 },
      { id: 'ALT-4', type: 'anomalous_behavior', severity: 'low',  status: 'open',      title: 'Velocidad inusualmente alta',                description: 'Objeto detectado a 95 km/h en zona de baja velocidad.', created_at: new Date(Date.now() - 300000).toISOString(), latitude: 4.720, longitude: -74.055 },
    ];
    this.users = [
      { id: 'U-1', username: 'admin',    email: 'admin@aeroguard.co',    first_name: 'Carlos',   last_name: 'Ramírez',   role: 'admin',    is_active: true, last_login: new Date().toISOString() },
      { id: 'U-2', username: 'operator1',email: 'op1@aeroguard.co',      first_name: 'María',    last_name: 'González',  role: 'operator', is_active: true, last_login: new Date(Date.now() - 3600000).toISOString() },
      { id: 'U-3', username: 'analyst1', email: 'analyst@aeroguard.co',  first_name: 'Roberto',  last_name: 'Pérez',     role: 'analyst',  is_active: true, last_login: new Date(Date.now() - 7200000).toISOString() },
      { id: 'U-4', username: 'operator2',email: 'op2@aeroguard.co',      first_name: 'Sofía',    last_name: 'Torres',    role: 'operator', is_active: false, last_login: new Date(Date.now() - 86400000).toISOString() },
    ];
    this.demoCredentials = [
      { username: 'admin',     password: 'Admin123!', role: 'Administrador' },
      { username: 'operator1', password: 'Oper123!',  role: 'Operador' },
      { username: 'analyst1',  password: 'Anal123!',  role: 'Analista' },
    ];
  },

  // Fake API methods
  async fakeLogin(username, password) {
    await this._delay(600);
    const cred = this.demoCredentials.find(c => c.username === username);
    if (!cred || cred.password !== password) throw new Error('Credenciales incorrectas.');
    const user = this.users.find(u => u.username === username);
    return { access_token: `mock_token_${username}`, user };
  },

  _delay: (ms) => new Promise(r => setTimeout(r, ms)),
};

MockService.init();
