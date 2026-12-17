// User-facing descriptions of failed service calls, shared by the server pages and the route
// handlers so the browser always receives the same `{ status, message, fieldErrors }` shape.
import { ApiError, ResponseValidationError } from '@roadfix/api-client';

export interface Failure {
  /** HTTP status the portal answers with: the service's status, or 502 when it gave none. */
  status: number;
  message: string;
  /** Per-field problems, for example of a rejected filter (HTTP 422). */
  fieldErrors: string[];
}

export type FailureSubject = 'campaigns' | 'metrics' | 'export' | 'authorities' | 'authority';

const NOUN: Record<FailureSubject, string> = {
  campaigns: 'the Campaign list',
  metrics: 'the Campaign_Metrics',
  export: 'the Campaign_Metrics export',
  authorities: 'the Authority list',
  authority: "this Authority's dashboard",
};

const VERB: Record<FailureSubject, string> = { campaigns: 'is', metrics: 'are', export: 'is', authorities: 'is', authority: 'is' };

const NOT_FOUND: Record<FailureSubject, string> = {
  campaigns: 'The Campaign list was not found.',
  metrics: 'The Campaign or Geographic_Unit was not found.',
  export: 'The Campaign or Geographic_Unit was not found.',
  authorities: 'The Authority list was not found.',
  authority: 'The Authority was not found.',
};

function capitalise(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** `{ errors: [{ field, message }] }`, the body of the metrics API's own 422 responses. */
function detailErrors(detail: unknown): string[] {
  if (typeof detail !== 'object' || detail === null || !('errors' in detail) || !Array.isArray(detail.errors)) {
    return [];
  }
  return (detail.errors as unknown[]).flatMap((entry) => {
    if (typeof entry !== 'object' || entry === null) {
      return [];
    }
    const { field, message } = entry as { field?: unknown; message?: unknown };
    return typeof message === 'string' ? [typeof field === 'string' && field !== '' ? `${field}: ${message}` : message] : [];
  });
}

function messageFor(status: number, subject: FailureSubject): string {
  const noun = NOUN[subject];
  switch (status) {
    case 401:
      return `Your session has ended. Sign in again to see ${noun}.`;
    case 403:
      return `You do not have permission to view ${noun}.`;
    case 404:
      return NOT_FOUND[subject];
    case 409:
      return 'This Campaign has not started yet, so it has no Campaign_Metrics.';
    case 422:
      return subject === 'authority' ? 'The financial year was not accepted.' : 'The filters were not accepted.';
    case 503:
      return `${capitalise(noun)} ${VERB[subject]} unavailable at the moment.`;
    default:
      return `${capitalise(noun)} could not be retrieved.`;
  }
}

export function describeFailure(error: unknown, subject: FailureSubject): Failure {
  if (error instanceof ApiError) {
    const fieldErrors = [...error.fieldErrors.map((e) => (e.field ? `${e.field}: ${e.message}` : e.message)), ...detailErrors(error.detail)];
    return { status: error.status, message: messageFor(error.status, subject), fieldErrors };
  }
  if (error instanceof ResponseValidationError) {
    return { status: 502, message: `${capitalise(NOUN[subject])} returned data the portal could not read.`, fieldErrors: [] };
  }
  // fetch rejects with a TypeError when the service cannot be reached.
  return { status: 502, message: `${capitalise(NOUN[subject])} could not be retrieved: the service did not answer.`, fieldErrors: [] };
}
