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
vi.mock('@clerk/react', () => ({
  useAuth: () => ({ getToken: async () => null, isSignedIn: true, isLoaded: true }),
  useUser: () => ({ isLoaded: true, isSignedIn: true, user: { fullName: 'Test Pilot', firstName: 'Test', primaryEmailAddress: { emailAddress: 'pilot@example.com' } } }),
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
