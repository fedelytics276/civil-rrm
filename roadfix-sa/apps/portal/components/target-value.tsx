// A formatted Campaign target, actual or variance value, shared by the Campaign_Dashboard and the
// Authority_Dashboard. "no target" and "no data" render with the shared indicator. Stateless.
import { NoData } from '@roadfix/ui';

/** A value or the "no target" / "no data" indicator. */
export function TargetValue({ text }: { text: string }) {
  return text === 'no target' || text === 'no data' ? <NoData label={text} /> : <>{text}</>;
}
