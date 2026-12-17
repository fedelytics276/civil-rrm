'use server';
// War_Room_Operator decisions: place unlocated Incidents (1.7), assign Incidents from the triage
// queue (6.5) and resolve ownership disputes (6.8, 6.9).
import {
  AuthorityAssignmentSchema,
  DisputeResolutionResultSchema,
  IncidentGeographySchema,
  validated,
} from '@roadfix/api-client';
import type { ActionState } from '../../../../lib/action-state';
import { geoIoClient, routingClient } from '../../../../lib/api';
import { runAction } from '../../../../lib/operations-actions';
import { AssignAuthorityFormSchema, AssignGeographyFormSchema, ResolveDisputeFormSchema } from '../../../../lib/operations-forms';

export async function assignGeography(_previous: ActionState, formData: FormData): Promise<ActionState> {
  return runAction({
    page: 'war-room',
    action: 'The geographic assignment',
    schema: AssignGeographyFormSchema,
    formData,
    perform: async (input, { session, config }) => {
      const geography = await validated(
        geoIoClient(config, session.accessToken).PUT('/incidents/{incident_id}/geography', {
          params: { path: { incident_id: input.incident_id } },
          body: { municipality_id: input.municipality_id, settlement_area_id: input.settlement_area_id },
        }),
        IncidentGeographySchema,
        'PUT /incidents/{incident_id}/geography',
      );
      return `Incident placed in ${geography.municipality_id ?? input.municipality_id}, ${geography.settlement_area_id ?? input.settlement_area_id} (Province ${geography.province_id ?? 'unknown'}); the "unlocated" flag is removed.`;
    },
  });
}

export async function assignAuthority(_previous: ActionState, formData: FormData): Promise<ActionState> {
  return runAction({
    page: 'war-room',
    action: 'The assignment',
    schema: AssignAuthorityFormSchema,
    formData,
    perform: async (input, { session, config }) => {
      const assignment = await validated(
        routingClient(config, session.accessToken).PUT('/incidents/{incident_id}/authority', {
          params: { path: { incident_id: input.incident_id } },
          body: { authority_id: input.authority_id },
        }),
        AuthorityAssignmentSchema,
        'PUT /incidents/{incident_id}/authority',
      );
      return `Incident assigned to ${assignment.authority_id} (status ${assignment.status}) and removed from the triage queue.`;
    },
  });
}

export async function resolveDispute(_previous: ActionState, formData: FormData): Promise<ActionState> {
  return runAction({
    page: 'disputes',
    action: 'The dispute resolution',
    schema: ResolveDisputeFormSchema,
    formData,
    perform: async (input, { session, config }) => {
      const result = await validated(
        routingClient(config, session.accessToken).POST('/ownership-disputes/{dispute_id}/resolution', {
          params: { path: { dispute_id: input.dispute_id } },
          body:
            input.resolution === 'reassigned'
              ? { resolution: input.resolution, authority_id: input.authority_id }
              : { resolution: input.resolution },
        }),
        DisputeResolutionResultSchema,
        'POST /ownership-disputes/{dispute_id}/resolution',
      );
      return input.resolution === 'reassigned'
        ? `Incident reassigned to ${result.incident_authority_id}${result.road_ownership_map_updated ? ' and the Road_Ownership_Map updated' : ''}; both Authorities are notified.`
        : `Current Authority ${result.incident_authority_id} confirmed; the dispute is closed and the disputing Authority notified.`;
    },
  });
}
