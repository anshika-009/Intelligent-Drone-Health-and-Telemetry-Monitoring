import '@testing-library/jest-dom/vitest';

class MockIntersectionObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}
Object.defineProperty(window, 'IntersectionObserver', { writable: true, value: MockIntersectionObserver });

// Tests render pages without a ClerkProvider, so stub the Clerk hooks/components.
// Signed-in user, no token: the store skips its backend polling.
import { vi } from 'vitest';
const stableGetToken = async () => null;
const stableAuth = { getToken: stableGetToken, isSignedIn: true, isLoaded: true };
const stableUser = {
  isLoaded: true,
  isSignedIn: true,
  user: {
    fullName: 'Test Pilot',
    firstName: 'Test',
    primaryEmailAddress: { emailAddress: 'pilot@example.com' },
  },
};
vi.mock('@clerk/react', () => ({
  useAuth: () => stableAuth,
  useUser: () => stableUser,
  UserButton: () => null,
  SignIn: () => null,
  SignUp: () => null,
  ClerkLoaded: ({ children }: { children: unknown }) => children,
  ClerkLoading: () => null,
  ClerkProvider: ({ children }: { children: unknown }) => children,
}));

// jsdom has no matchMedia (used for the light/dark theme).
Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: (query: string) => ({
    matches: false, media: query, onchange: null,
    addEventListener: () => {}, removeEventListener: () => {},
    addListener: () => {}, removeListener: () => {}, dispatchEvent: () => false,
  }),
});

if (typeof globalThis.WebSocket === 'undefined') {
  globalThis.WebSocket = class {
    static OPEN = 1;
    readyState = 0;
    close() {}
  } as unknown as typeof WebSocket;
}

const jsonResponse = (data: unknown, status = 200) =>
  Promise.resolve(
    new Response(JSON.stringify(data), {
      status,
      headers: { 'Content-Type': 'application/json' },
    }),
  );

export const mockFetch = vi.fn((input: RequestInfo | URL) => {
  const url = String(input);
  if (url.endsWith('/alerts')) {
    return jsonResponse([
      {
        id: 'RULE-MOTOR-VIBRATION',
        timestamp: '2026-12-18T00:00:00Z',
        severity: 'WARNING',
        source: 'Motor rule',
        title: 'Motor vibration above baseline',
        explanation: 'Vibration crossed threshold.',
        metric: '0.52 g',
        recommendation: 'Inspect motor.',
        acknowledged: false,
      },
    ]);
  }
  if (url.endsWith('/flights')) {
    return jsonResponse([{ id: 7, samples: 2 }]);
  }
  if (url.endsWith('/flights/7')) {
    return jsonResponse({
      id: 7,
      telemetry: [
        {
          timestamp: '2026-12-18T00:00:00Z',
          latitude: 37.77,
          longitude: -122.41,
          altitude: 25,
          ground_speed: 6,
          heading: 90,
          health_score: 94,
          gps_fix: true,
        },
        {
          timestamp: '2026-12-18T00:00:10Z',
          latitude: 37.771,
          longitude: -122.411,
          altitude: 30,
          ground_speed: 8,
          heading: 95,
          health_score: 88,
          gps_fix: true,
        },
      ],
      ai_predictions: [
        {
          id: 1,
          ts: '2026-12-18T00:00:00Z',
          mode: 'shadow',
          model_name: 'iforest-v2',
          model_version: '2.0.0',
          status: 'ok',
          score: 0.25,
          level: 'normal',
        },
        {
          id: 2,
          ts: '2026-12-18T00:00:10Z',
          mode: 'shadow',
          model_name: 'iforest-v2',
          model_version: '2.0.0',
          status: 'ok',
          score: 0.78,
          level: 'anomaly',
        },
      ],
    });
  }
  if (url.endsWith('/maintenance')) {
    return jsonResponse([
      {
        id: 'MNT-001',
        drone_id: 'DRONE-01',
        component: 'Motor 2',
        issue: 'Potential bearing wear',
        recommendation: 'Inspect motor bearing.',
        severity: 'Medium',
        status: 'Pending',
        source: 'operator',
        created_at: '2026-12-18T00:00:00Z',
        updated_at: '2026-12-18T00:00:00Z',
      },
    ]);
  }
  if (url.endsWith('/ai/feedback')) {
    return jsonResponse({ id: 1, vote: 'down' }, 201);
  }
  return jsonResponse([]);
});

vi.stubGlobal('fetch', mockFetch);
