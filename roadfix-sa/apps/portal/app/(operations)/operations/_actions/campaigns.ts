'use server';
// Campaign creation by the War_Room (2.1, 2.4) and participation by Roads_Managers (2.6, 2.10).
import { CampaignParticipantSchema, CampaignSchema, validated } from '@roadfix/api-client';
import type { ActionState } from '../../../../lib/action-state';
import { campaignsClient } from '../../../../lib/api';
import { formatDate } from '../../../../lib/format';
import { FormProblem, runAction } from '../../../../lib/operations-actions';
import { campaignDefinition, CampaignFormSchema, ParticipationFormSchema } from '../../../../lib/operations-forms';

export async function createCampaign(_previous: ActionState, formData: FormData): Promise<ActionState> {
  return runAction({
    page: 'campaigns',
    action: 'The Campaign',
    schema: CampaignFormSchema,
    formData,
    perform: async (input, { session, config }) => {
      const definition = campaignDefinition(input);
      if (!definition.ok) {
        throw new FormProblem(definition.problems);
      }
      const campaign = await validated(
        campaignsClient(config, session.accessToken).POST('/campaigns', { body: definition.body }),
        CampaignSchema,
        'POST /campaigns',
      );
      return `Campaign "${campaign.name}" created with status ${campaign.status}, from ${formatDate(campaign.start_date)} to ${formatDate(campaign.end_date)}.`;
    },
  });
}

export async function confirmParticipation(_previous: ActionState, formData: FormData): Promise<ActionState> {
  return runAction({
    page: 'campaigns',
    action: 'The participation',
    schema: ParticipationFormSchema,
    formData,
    perform: async (input, { session, config }) => {
      const participant = await validated(
        campaignsClient(config, session.accessToken).POST('/campaigns/{campaign_id}/participants/{authority_id}', {
          params: { path: { campaign_id: input.campaign_id, authority_id: input.authority_id } },
        }),
        CampaignParticipantSchema,
        'POST /campaigns/{campaign_id}/participants/{authority_id}',
      );
      return `${participant.authority_name} is recorded as a participant from ${formatDate(participant.confirmed_on)}.`;
    },
  });
}
