import 'server-only';
import { revalidatePath } from 'next/cache';
import type { z } from 'zod';
import type { ActionState } from './action-state';
import { loadConfig, type PortalConfig } from './config';
import type { Failure } from './failures';
import { OPERATIONS_PAGES, type OperationsPageId } from './navigation';
import { describeActionFailure } from './operations-failures';
import { formValues, issueMessages } from './operations-forms';
import { operationsSession } from './server-session';
import type { Session } from './session';

// The shared body of every operations Server Action: check the session and the page role, validate
// the form with Zod, call the service with the user's access token (added on the server), and
// refresh the page so it shows the new state. The services authorise each change themselves.

export interface ActionContext {
  session: Session;
  config: PortalConfig;
}

/** Thrown by `perform` for a problem found after Zod validation, before any service call. */
export class FormProblem extends Error {
  override readonly name = 'FormProblem';
  constructor(readonly problems: string[]) {
    super(problems.join('; '));
  }
}

function failed(failure: Failure): ActionState {
  return { status: 'failed', failure, at: Date.now() };
}

export async function runAction<S extends z.ZodType>(options: {
  page: OperationsPageId;
  /** Names the change in messages, for example "The verification". */
  action: string;
  schema: S;
  formData: FormData;
  /** Performs the change and returns the confirmation shown to the user. */
  perform: (input: z.output<S>, context: ActionContext) => Promise<string>;
}): Promise<ActionState> {
  const gate = await operationsSession(options.page);
  if (!('session' in gate)) {
    return failed({ status: gate.status, message: gate.message, fieldErrors: [] });
  }
  const parsed = options.schema.safeParse(formValues(options.formData));
  if (!parsed.success) {
    return failed({ status: 422, message: `${options.action} was not sent. Correct the values below.`, fieldErrors: issueMessages(parsed.error) });
  }
  let message: string;
  try {
    message = await options.perform(parsed.data, { session: gate.session, config: loadConfig() });
  } catch (error) {
    if (error instanceof FormProblem) {
      return failed({ status: 422, message: `${options.action} was not sent. Correct the values below.`, fieldErrors: error.problems });
    }
    return failed(describeActionFailure(error, options.action));
  }
  const page = OPERATIONS_PAGES.find((candidate) => candidate.id === options.page);
  if (page) {
    revalidatePath(page.href);
  }
  return { status: 'done', message, at: Date.now() };
}
