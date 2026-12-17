'use server';
// Triage_Officer decisions on received Incidents (Requirements 5.5-5.7).
import { IncidentMergeOutcomeSchema, IncidentTriageOutcomeSchema, validated } from '@roadfix/api-client';
import type { ActionState } from '../../../../lib/action-state';
import { dedupClient } from '../../../../lib/api';
import { runAction } from '../../../../lib/operations-actions';
import { MergeFormSchema, RejectFormSchema, VerifyFormSchema } from '../../../../lib/operations-forms';

export async function verifyIncident(_previous: ActionState, formData: FormData): Promise<ActionState> {
  return runAction({
    page: 'triage',
    action: 'The verification',
    schema: VerifyFormSchema,
    formData,
    perform: async (input, { session, config }) => {
      const outcome = await validated(
        dedupClient(config, session.accessToken).POST('/incidents/{incident_id}/verify', {
          params: { path: { incident_id: input.incident_id } },
          body: { severity: input.severity },
        }),
        IncidentTriageOutcomeSchema,
        'POST /incidents/{incident_id}/verify',
      );
      return `Incident verified with Severity ${input.severity}; status ${outcome.status}. It is routed to its owning Authority next.`;
    },
  });
}

export async function rejectIncident(_previous: ActionState, formData: FormData): Promise<ActionState> {
  return runAction({
    page: 'triage',
    action: 'The rejection',
    schema: RejectFormSchema,
    formData,
    perform: async (input, { session, config }) => {
      const outcome = await validated(
        dedupClient(config, session.accessToken).POST('/incidents/{incident_id}/reject', {
          params: { path: { incident_id: input.incident_id } },
          body: { reason: input.reason },
        }),
        IncidentTriageOutcomeSchema,
        'POST /incidents/{incident_id}/reject',
      );
      return `Incident rejected as "${input.reason}"; its ${String(outcome.linked_report_count)} linked Reports are kept.`;
    },
  });
}

export async function mergeIncidents(_previous: ActionState, formData: FormData): Promise<ActionState> {
  return runAction({
    page: 'triage',
    action: 'The merge',
    schema: MergeFormSchema,
    formData,
    perform: async (input, { session, config }) => {
      const outcome = await validated(
        dedupClient(config, session.accessToken).POST('/incidents/merge', {
          body: {
            incident_ids: [input.surviving_incident_id, input.duplicate_incident_id],
            surviving_incident_id: input.surviving_incident_id,
          },
        }),
        IncidentMergeOutcomeSchema,
        'POST /incidents/merge',
      );
      return `Incidents merged: the surviving Incident now has ${String(outcome.linked_report_count)} linked Reports and the other is rejected as a duplicate.`;
    },
  });
}
