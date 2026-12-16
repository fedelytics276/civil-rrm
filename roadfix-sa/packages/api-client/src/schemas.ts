// Zod validators for responses at the client boundary.
//
// Each schema is checked against the generated OpenAPI type with `satisfies`, so a service change
// that adds, removes or retypes a field breaks `tsc` here until the validator is updated. Unknown
// keys are stripped, so the parsed value only ever carries fields the front end knows about.
import { z } from 'zod';

import type { common } from './generated/index.js';

type CommonSchemas = common.components['schemas'];

/** The 11 Platform roles (Requirements 17.1 and 28.1), in the order the services declare them. */
export const RoleSchema = z.enum([
  'public_reporter',
  'triage_officer',
  'roads_manager',
  'inspector',
  'contractor',
  'war_room_operator',
  'auditor',
  'platform_administrator',
  'drone_operator',
  'information_officer',
  'model_reviewer',
]) satisfies z.ZodType<CommonSchemas['Role']>;

export type Role = z.infer<typeof RoleSchema>;

export const ROLES: readonly Role[] = RoleSchema.options;

export const RoleBindingViewSchema = z.object({
  role: RoleSchema,
  authority_id: z.string().nullable(),
  contractor_id: z.uuid().nullable(),
}) satisfies z.ZodType<CommonSchemas['RoleBindingView']>;

export type RoleBindingView = z.infer<typeof RoleBindingViewSchema>;

/** `GET /auth/me`: the signed-in caller's roles, used by the portals only for navigation. */
export const PrincipalViewSchema = z.object({
  subject: z.string().min(1),
  roles: z.array(RoleSchema),
  bindings: z.array(RoleBindingViewSchema),
  mfa: z.boolean(),
  requires_mfa: z.boolean(),
}) satisfies z.ZodType<CommonSchemas['PrincipalView']>;

export type PrincipalView = z.infer<typeof PrincipalViewSchema>;

/** FastAPI request-validation error body (HTTP 422): one entry per failing field. */
export const HttpValidationErrorSchema = z.object({
  detail: z.array(
    z.object({
      loc: z.array(z.union([z.string(), z.number()])),
      msg: z.string(),
      type: z.string(),
    }),
  ),
});

export type HttpValidationError = z.infer<typeof HttpValidationErrorSchema>;

/** Error body raised with `HTTPException(detail=...)`: a message or a structured detail. */
export const HttpErrorSchema = z.object({ detail: z.unknown() });
