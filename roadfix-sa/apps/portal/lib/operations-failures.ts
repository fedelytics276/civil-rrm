// User-facing descriptions of failed calls from the operations pages: reads of queues and lists,
// and changes (verify, assign, create, save, ...). Every failure has the `{ status, message,
// fieldErrors }` shape of lib/failures.ts. Pure functions only.
import { ApiError, ResponseValidationError } from '@roadfix/api-client';
import type { Failure } from './failures';

function capitalise(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function text(value: unknown): string | undefined {
  return typeof value === 'string' && value.trim() !== '' ? value : undefined;
}

/** What one entry of an `errors`, `failures` or `violations` list says, with what it is about. */
function entryMessage(entry: unknown): string | undefined {
  if (!isRecord(entry)) {
    return text(entry);
  }
  const subject =
    text(entry.field) ?? text(entry.incident_id) ?? text(entry.feature_id) ?? text(entry.unit_id) ?? text(entry.road_segment_id);
  let message = text(entry.message);
  if (message === undefined && Array.isArray(entry.problems)) {
    const problems = entry.problems.map((problem) => (isRecord(problem) ? (text(problem.message) ?? text(problem.reason)) : text(problem)));
    message = problems.filter((p): p is string => p !== undefined).join('; ');
  }
  if (message === undefined && Array.isArray(entry.reasons)) {
    message = entry.reasons.filter((r): r is string => typeof r === 'string').join('; ');
  }
  if (message === undefined || message === '') {
    return undefined;
  }
  return subject === undefined ? message : `${subject}: ${message}`;
}

/**
 * Every problem a service named in an error body. The services answer with one of: a string;
 * `{ field, message }`; `{ errors: [...] }` (field errors); `{ failures: [...] }` (per-Incident or
 * per-feature failures); `{ violations: [...] }` (dispute, hierarchy and ownership rules); or
 * `{ reason, message }` (refused participation).
 */
export function serviceProblems(detail: unknown): string[] {
  if (!isRecord(detail)) {
    return [];
  }
  const problems: string[] = [];
  const field = text(detail.field);
  const fieldMessage = text(detail.message);
  if (field !== undefined && fieldMessage !== undefined) {
    problems.push(`${field}: ${fieldMessage}`);
  }
  for (const key of ['errors', 'failures', 'violations'] as const) {
    const list = detail[key];
    if (Array.isArray(list)) {
      problems.push(...list.map(entryMessage).filter((m): m is string => m !== undefined));
    }
  }
  if (Array.isArray(detail.failing_unit_ids) && problems.length === 0) {
    problems.push(`Failing Geographic_Units: ${detail.failing_unit_ids.filter((id) => typeof id === 'string').join(', ')}`);
  }
  if (typeof detail.total_failing_features === 'number') {
    problems.push(`${String(detail.total_failing_features)} failing features in total.`);
  }
  // A rejected GeoJSON file without per-feature failures (invalid file, size or feature limit).
  const reason = text(detail.reason);
  if (problems.length === 0 && reason !== undefined && text(detail.message) !== undefined) {
    problems.push(reason);
  }
  return problems;
}

/** The service's own sentence for a refused change: a string detail, or `detail.message`. */
function serviceMessage(detail: unknown): string | undefined {
  if (typeof detail === 'string') {
    return text(detail);
  }
  if (isRecord(detail)) {
    return text(detail.message) ?? (detail.field === undefined ? text(detail.reason) : undefined);
  }
  return undefined;
}

/** `text` without its final full stop, to continue a sentence. */
function clause(value: string): string {
  return value.replace(/\.\s*$/, '');
}

function fastApiFieldErrors(error: ApiError): string[] {
  return error.fieldErrors.map((e) => (e.field ? `${e.field}: ${e.message}` : e.message));
}

/** A failed read of `noun`, for example "the War_Room triage queue". */
export function describeReadFailure(error: unknown, noun: string): Failure {
  if (error instanceof ApiError) {
    const fieldErrors = [...fastApiFieldErrors(error), ...serviceProblems(error.detail)];
    const messages: Record<number, string> = {
      401: `Your session has ended. Sign in again to see ${noun}.`,
      403: `You do not have permission to view ${noun}.`,
      404: `${capitalise(noun)} was not found.`,
      422: `The request for ${noun} was not accepted.`,
      503: `${capitalise(noun)} is unavailable at the moment.`,
    };
    return { status: error.status, message: messages[error.status] ?? `${capitalise(noun)} could not be retrieved.`, fieldErrors };
  }
  if (error instanceof ResponseValidationError) {
    return { status: 502, message: `${capitalise(noun)} returned data the portal could not read.`, fieldErrors: [] };
  }
  return { status: 502, message: `${capitalise(noun)} could not be retrieved: the service did not answer.`, fieldErrors: [] };
}

/**
 * A refused or failed change. `action` names it, for example "The verification". A refusal keeps
 * the service's explanation (state conflicts, unknown records) and lists every failing value; an
 * Audit_Log outage (503) says the change was not saved (Requirement 16.6).
 */
export function describeActionFailure(error: unknown, action: string): Failure {
  if (error instanceof ApiError) {
    const fieldErrors = [...fastApiFieldErrors(error), ...serviceProblems(error.detail)];
    const own = serviceMessage(error.detail);
    switch (error.status) {
      case 401:
        return { status: 401, message: 'Your session has ended. Sign in again, then repeat the change.', fieldErrors: [] };
      case 403:
        return { status: 403, message: `${action} was refused: you do not have permission for this record.`, fieldErrors: [] };
      case 404:
        return { status: 404, message: `${action} was refused: ${clause(own ?? 'the record was not found')}.`, fieldErrors };
      case 409:
        return { status: 409, message: `${action} was refused: ${clause(own ?? 'the record has changed')}.`, fieldErrors };
      case 413:
      case 422:
        return { status: error.status, message: `${action} was refused. ${own ?? 'Check the values below.'}`, fieldErrors };
      case 503:
        return { status: 503, message: `${action} was not saved: the service is unavailable. Nothing was changed; try again.`, fieldErrors: [] };
      default:
        return { status: error.status, message: `${action} failed.`, fieldErrors };
    }
  }
  if (error instanceof ResponseValidationError) {
    return { status: 502, message: `${action} was sent, but the answer could not be read. Reload the page to see the result.`, fieldErrors: [] };
  }
  return { status: 502, message: `${action} failed: the service did not answer. Nothing was confirmed; try again.`, fieldErrors: [] };
}
