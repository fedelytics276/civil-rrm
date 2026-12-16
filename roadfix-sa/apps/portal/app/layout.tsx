import 'maplibre-gl/dist/maplibre-gl.css';
import '@roadfix/ui/styles.css';
import './globals.css';

import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: { default: 'RoadFix SA portal', template: '%s | RoadFix SA portal' },
  description: 'National pothole management: campaigns, Authorities, War Room operations and administration.',
  robots: { index: false, follow: false },
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en-ZA">
      <body>{children}</body>
    </html>
  );
}
