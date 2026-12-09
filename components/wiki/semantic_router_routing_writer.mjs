import fs from "node:fs";
import path from "node:path";

export const ROUTING_TELEMETRY_DIRECTORY = "/opt/lab/.openclaw/workspace/v3/telemetry";
export const ROUTING_TELEMETRY_MAX_BYTES = 4 * 1024 * 1024;
export const ROUTING_EVENT_MAX_LINE_BYTES = 4096;

const TASK_ID = /^(?:TASK-[A-Za-z0-9_-]{8,}|[0-9]{8}T[0-9]{6}Z-[a-f0-9]{8})$/;
const IDENTIFIER = /^[A-Za-z0-9_.:-]{1,96}$/;
const ROUTE_RESULTS = new Set(["specialist", "main", "main_fallback", "unmatched", "explicit_specialist", "unavailable"]);

function projectDecision(input, now) {
  if (!input || typeof input !== "object" || Array.isArray(input)) return null;
  const requester = input.requester;
  const selectedAgent = input.selected_agent ?? input.selectedAgent;
  const routeResult = input.route_result ?? input.routeResult;
  const taskId = input.task_id ?? input.taskId ?? null;
  const matchedRuleId = input.matched_rule_id ?? input.matchedRuleId ?? null;
  const priority = input.matched_priority ?? input.matchedPriority ?? null;
  const handoffCount = input.handoff_count ?? input.handoffCount ?? 0;
  const timestamp = input.timestamp ?? now();
  if (taskId !== null && (typeof taskId !== "string" || !TASK_ID.test(taskId))) return null;
  if (typeof requester !== "string" || !IDENTIFIER.test(requester)) return null;
  if (typeof selectedAgent !== "string" || !IDENTIFIER.test(selectedAgent)) return null;
  if (!ROUTE_RESULTS.has(routeResult)) return null;
  if (matchedRuleId !== null && (typeof matchedRuleId !== "string" || !IDENTIFIER.test(matchedRuleId))) return null;
  if (priority !== null && (!Number.isInteger(priority) || priority < -10000 || priority > 10000)) return null;
  if (!Number.isInteger(handoffCount) || handoffCount < 0 || handoffCount > 8) return null;
  if (typeof timestamp !== "string" || !Number.isFinite(Date.parse(timestamp))) return null;
  return {
    schema_version: 1,
    event: "routing_decision",
    timestamp,
    task_id: taskId,
    correlation_status: taskId === null ? "PARTIAL" : "EXACT",
    requester,
    matched_rule_id: matchedRuleId,
    matched_priority: priority,
    selected_agent: selectedAgent,
    route_result: routeResult,
    handoff_count: handoffCount,
  };
}

/**
 * Best-effort append-only metadata writer for a future semantic-router hook.
 * It is intentionally not imported by the active Gateway plugin in V1.3.
 */
export function appendRoutingDecision(input, options = {}) {
  const now = options.now ?? (() => new Date().toISOString());
  const maxBytes = options.maxBytes ?? ROUTING_TELEMETRY_MAX_BYTES;
  const maxLineBytes = options.maxLineBytes ?? ROUTING_EVENT_MAX_LINE_BYTES;
  const directory = options.telemetryDirectory ?? ROUTING_TELEMETRY_DIRECTORY;
  const record = projectDecision(input, now);
  if (!record) return { status: "INVALID" };
  const line = Buffer.from(`${JSON.stringify(record)}\n`, "utf8");
  if (line.length > maxLineBytes) return { status: "LINE_TOO_LARGE" };
  let fd;
  try {
    fs.mkdirSync(directory, { recursive: true, mode: 0o700 });
    const directoryStat = fs.statSync(directory);
    if (process.platform !== "win32" && (directoryStat.mode & 0o077) !== 0) return { status: "UNSAFE_DIRECTORY_MODE" };
    const filePath = path.join(directory, "routing-events.jsonl");
    fd = fs.openSync(filePath, "a", 0o600);
    const fileStat = fs.fstatSync(fd);
    if (process.platform !== "win32" && (fileStat.mode & 0o077) !== 0) return { status: "UNSAFE_FILE_MODE" };
    if (fileStat.size + line.length > maxBytes) return { status: "CAP_REACHED" };
    let written = 0;
    while (written < line.length) written += fs.writeSync(fd, line, written, line.length - written);
    return { status: "WRITTEN", taskId: record.task_id, correlationStatus: record.correlation_status };
  } catch {
    return { status: "UNAVAILABLE" };
  } finally {
    if (fd !== undefined) {
      try { fs.closeSync(fd); } catch { /* A telemetry failure must not affect routing. */ }
    }
  }
}
