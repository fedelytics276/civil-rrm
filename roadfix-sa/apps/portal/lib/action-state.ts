// Result of an operations Server Action, shown by the form that submitted it.
import type { Failure } from './failures';

export type ActionState =
  | { status: 'idle' }
  /** `at` distinguishes two identical results in a row, so each is announced. */
  | { status: 'done'; message: string; at: number }
  | { status: 'failed'; failure: Failure; at: number };

export const IDLE: ActionState = { status: 'idle' };

/** The signature React's `useActionState` expects of an operations Server Action. */
export type OperationsAction = (previous: ActionState, formData: FormData) => Promise<ActionState>;
