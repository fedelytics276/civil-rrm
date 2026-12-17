'use server';
// Platform_Administrator changes: per-Authority configuration (18.1-18.4) and user roles (17.9).
import { AuthorityConfigSchema, StoredRoleBindingSchema, validated } from '@roadfix/api-client';
import type { ActionState } from '../../../../lib/action-state';
import { commonClient } from '../../../../lib/api';
import { runAction } from '../../../../lib/operations-actions';
import {
  AssignRoleFormSchema,
  ChangeRoleFormSchema,
  configChange,
  ConfigFormSchema,
  RevokeRoleFormSchema,
} from '../../../../lib/operations-forms';

export async function saveConfiguration(_previous: ActionState, formData: FormData): Promise<ActionState> {
  return runAction({
    page: 'configuration',
    action: 'The configuration change',
    schema: ConfigFormSchema,
    formData,
    perform: async (input, { session, config }) => {
      const saved = await validated(
        commonClient(config, session.accessToken).PUT('/authorities/{authority_id}/config', {
          params: { path: { authority_id: input.authority_id } },
          body: configChange(input),
        }),
        AuthorityConfigSchema,
        'PUT /authorities/{authority_id}/config',
      );
      const routing = saved.routing.blocked
        ? ` Routing to this Authority stays blocked until ${saved.routing.missing.map((m) => m.label).join(' and ')} are set.`
        : '';
      return `Configuration saved (version ${String(saved.version)}). New Incidents and Work_Orders use it within 5 minutes.${routing}`;
    },
  });
}

export async function assignRole(_previous: ActionState, formData: FormData): Promise<ActionState> {
  return runAction({
    page: 'users',
    action: 'The role assignment',
    schema: AssignRoleFormSchema,
    formData,
    perform: async (input, { session, config }) => {
      const stored = await validated(
        commonClient(config, session.accessToken).POST('/admin/users/{user_id}/role-bindings', {
          params: { path: { user_id: input.user_id } },
          body: { role: input.role, authority_id: input.authority_id, contractor_id: input.contractor_id },
        }),
        StoredRoleBindingSchema,
        'POST /admin/users/{user_id}/role-bindings',
      );
      return `Role ${stored.role} assigned. It applies to the user's requests within 5 minutes.`;
    },
  });
}

export async function changeRole(_previous: ActionState, formData: FormData): Promise<ActionState> {
  return runAction({
    page: 'users',
    action: 'The role change',
    schema: ChangeRoleFormSchema,
    formData,
    perform: async (input, { session, config }) => {
      const stored = await validated(
        commonClient(config, session.accessToken).PUT('/admin/role-bindings/{binding_id}', {
          params: { path: { binding_id: input.binding_id } },
          body: { role: input.role, authority_id: input.authority_id, contractor_id: input.contractor_id },
        }),
        StoredRoleBindingSchema,
        'PUT /admin/role-bindings/{binding_id}',
      );
      return `Role changed to ${stored.role}${stored.authority_id === null ? '' : ` for ${stored.authority_id}`}. It applies within 5 minutes.`;
    },
  });
}

export async function revokeRole(_previous: ActionState, formData: FormData): Promise<ActionState> {
  return runAction({
    page: 'users',
    action: 'The revocation',
    schema: RevokeRoleFormSchema,
    formData,
    perform: async (input, { session, config }) => {
      const { response, error } = await commonClient(config, session.accessToken).DELETE('/admin/role-bindings/{binding_id}', {
        params: { path: { binding_id: input.binding_id } },
      });
      if (!response.ok) {
        // `validated` turns the error status into the shared ApiError; a 204 has no body to check.
        await validated(Promise.resolve({ error, response }), StoredRoleBindingSchema, 'DELETE /admin/role-bindings/{binding_id}');
      }
      return 'Role revoked. The user loses it within 5 minutes.';
    },
  });
}
