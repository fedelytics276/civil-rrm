import type { Metadata } from 'next';
import { ROLES, UserAccountListSchema, validated, type AuthorityOption, type Role } from '@roadfix/api-client';
import { Alert } from '@roadfix/ui';
import { ActionForm } from '../../../../components/action-form';
import { roleLabel } from '../../../../components/portal-shell';
import { AuthoritySelect, LoadFailure, OperationsHeader, TextField } from '../../../../components/operations';
import { commonClient } from '../../../../lib/api';
import { loadConfig } from '../../../../lib/config';
import { load, loadAuthorities } from '../../../../lib/operations-data';
import { requireOperationsPage } from '../../../../lib/server-session';
import { assignRole, changeRole, revokeRole } from '../_actions/administration';

export const metadata: Metadata = { title: 'Users and roles' };

function RoleFields({ authorities, role, authorityId, contractorId }: { authorities: readonly AuthorityOption[]; role?: Role; authorityId?: string | null; contractorId?: string | null }) {
  return (
    <div className="form-grid">
      <label className="field">
        <span>Role</span>
        <select name="role" defaultValue={role ?? ''} required>
          <option value="">Choose a role</option>
          {ROLES.map((value) => (
            <option key={value} value={value}>
              {roleLabel(value)}
            </option>
          ))}
        </select>
      </label>
      <AuthoritySelect
        name="authority_id"
        label="Authority (Triage_Officer, Roads_Manager)"
        authorities={authorities}
        defaultValue={authorityId ?? ''}
        required={false}
      />
      <TextField name="contractor_id" label="Contractor identifier (Contractor role)" defaultValue={contractorId ?? ''} />
    </div>
  );
}

/**
 * Platform_Administrator user management: assign, change and revoke each user's roles and their
 * Authority or Contractor (17.1, 17.9). Changes apply to the user's requests within 5 minutes and
 * are recorded in the Audit_Log with the previous and new role and Authority.
 */
export default async function UsersPage() {
  const { session } = await requireOperationsPage('users');
  const config = loadConfig();
  const [users, authorities] = await Promise.all([
    load('the user list', () => validated(commonClient(config, session.accessToken).GET('/admin/users'), UserAccountListSchema, 'GET /admin/users')),
    loadAuthorities(config, session),
  ]);
  const authorityList = authorities.ok ? authorities.value : [];
  return (
    <>
      <OperationsHeader title="Users and roles">
        <p className="note">User accounts are created at first sign-in through the identity provider; roles are managed here.</p>
      </OperationsHeader>
      {authorities.ok ? null : <LoadFailure failure={authorities.failure} retryHref="/operations/users" />}
      {!users.ok ? (
        <LoadFailure failure={users.failure} retryHref="/operations/users" />
      ) : users.value.length === 0 ? (
        <Alert title="No user accounts yet." />
      ) : (
        users.value.map((user) => (
          <section key={user.user_id} className="dashboard-section form-panel" aria-labelledby={`user-${user.user_id}`}>
            <h2 id={`user-${user.user_id}`}>
              {user.display_name ?? user.subject}
              <span className="unit-level">
                {user.subject}
                {user.is_active ? '' : ' · inactive'}
              </span>
            </h2>
            {user.bindings.length === 0 ? <p className="note">No roles.</p> : null}
            {user.bindings.map((binding) => (
              <div key={binding.binding_id} className="binding-row">
                <ActionForm action={changeRole} submitLabel="Change role" label={`Change ${roleLabel(binding.role)} of ${user.subject}`}>
                  <input type="hidden" name="binding_id" value={binding.binding_id} />
                  <RoleFields authorities={authorityList} role={binding.role} authorityId={binding.authority_id} contractorId={binding.contractor_id} />
                </ActionForm>
                <ActionForm action={revokeRole} submitLabel="Revoke" label={`Revoke ${roleLabel(binding.role)} of ${user.subject}`}>
                  <input type="hidden" name="binding_id" value={binding.binding_id} />
                </ActionForm>
              </div>
            ))}
            <details>
              <summary>Assign another role</summary>
              <ActionForm action={assignRole} submitLabel="Assign role" label={`Assign a role to ${user.subject}`} resetOnSuccess>
                <input type="hidden" name="user_id" value={user.user_id} />
                <RoleFields authorities={authorityList} />
              </ActionForm>
            </details>
          </section>
        ))
      )}
    </>
  );
}
