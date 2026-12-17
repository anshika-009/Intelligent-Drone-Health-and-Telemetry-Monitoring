import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, beforeEach, vi } from 'vitest';
import { AppProvider } from '../store/AppStore';
import { LandingPage } from '../pages/public/LandingPage';
import { AuthPage } from '../pages/public/AuthPage';
import { DashboardPage, HealthPage, AlertsPage, MaintenancePage, ReplayPage, SettingsPage } from '../pages/app/AppPages';
import { AppShell } from '../layouts/AppShell';
import { AiAdvisoryNotice, AiInsightsPanel } from '../components/AiInsightsPanel';
import { mockFetch } from './setup';
import type { AiBlock } from '../types';

function renderWithProviders(ui: React.ReactNode, initialEntries = ['/']) {
  return render(<MemoryRouter initialEntries={initialEntries}><AppProvider>{ui}</AppProvider></MemoryRouter>);
}

beforeEach(() => {
  localStorage.clear();
  mockFetch.mockClear();
  vi.stubGlobal('WebSocket', class { static OPEN = 1; readyState = 0; close() {} } as unknown as typeof WebSocket);
});

describe('public and authentication surfaces', () => {
  it('renders the complete landing story and primary actions', () => {
    renderWithProviders(<LandingPage/>);
    expect(screen.getByRole('heading', { name: /Understand your drone before it fails/i })).toBeInTheDocument();
    expect(screen.getByText('Raw telemetry is not the mission.')).toBeInTheDocument();
    expect(screen.getByText('From measurement to a better decision.')).toBeInTheDocument();
    expect(screen.getAllByRole('link', { name: /Launch monitor/i })).toHaveLength(1);
    expect(screen.getByText('See inside the decision.')).toBeInTheDocument();
    expect(screen.getByText('BATTERY')).toBeInTheDocument();
    expect(screen.getAllByText('MOTORS').length).toBeGreaterThan(0);
    expect(screen.getByAltText('Industrial drone airframe')).toBeInTheDocument();
  });

  it('renders the Clerk authentication surface and back navigation', () => {
    renderWithProviders(<AuthPage mode="login"/>);
    expect(screen.getByRole('heading', { name: /Understand the aircraft behind the data/i })).toBeInTheDocument();
    expect(screen.getByText('Simulator ready')).toBeInTheDocument();
    expect(screen.getByText('Explainable rules')).toBeInTheDocument();
    expect(screen.getByText('Protected workspace')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Back to IDHTM/i })).toBeInTheDocument();
  });
});

describe('protected operational surfaces', () => {
  it('renders live dashboard telemetry and flight start controls', () => {
    renderWithProviders(<DashboardPage/>);
    expect(screen.getByText('Flight overview')).toBeInTheDocument();
    expect(screen.getByText('Aircraft health')).toBeInTheDocument();
    expect(screen.getByText('FLIGHT NOT STARTED')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Start flight/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Normal Flight/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Zoom in' })).toBeInTheDocument();
    expect(screen.getAllByText(/© OpenStreetMap contributors/i).length).toBeGreaterThan(0);
    expect(screen.getByText('Prepare the aircraft')).toBeInTheDocument();
  });

  it('opens the scenario picker and changes the selected scenario', () => {
    renderWithProviders(<DashboardPage/>);
    fireEvent.click(screen.getByRole('button', { name: /Normal Flight/i }));
    expect(screen.getByText('Motor Vibration')).toBeInTheDocument();
    const motorButtons = screen.getAllByRole('button', { name: /Motor Vibration/i });
    fireEvent.click(motorButtons[motorButtons.length - 1]);
    expect(screen.getAllByRole('button', { name: /Motor Vibration/i }).length).toBeGreaterThan(0);
  });

  it('shows health components, score bars, and a maintenance handoff', () => {
    renderWithProviders(<HealthPage/>);
    expect(screen.getByText('Health monitoring')).toBeInTheDocument();
    expect(screen.getAllByRole('meter', { name: /Health score 82 out of 100/i }).length).toBeGreaterThanOrEqual(2);
    expect(screen.getByRole('link', { name: /Create maintenance task/i })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /GPS98/i }));
    expect(screen.getByAltText('GPS component')).toBeInTheDocument();
    expect(document.querySelectorAll('img').length).toBeGreaterThanOrEqual(6);
  });

  it('acknowledges an alert and records operator thumbs feedback', async () => {
    renderWithProviders(<AlertsPage/>);
    const ackBtn = await screen.findByRole('button', { name: 'Acknowledge' });
    fireEvent.click(ackBtn);
    expect(screen.getByRole('button', { name: 'Acknowledged' })).toBeInTheDocument();

    const thumbDown = screen.getByRole('button', { name: /Flag false alarm Motor vibration above baseline/i });
    fireEvent.click(thumbDown);
    await waitFor(() => expect(thumbDown).toHaveClass('active', 'down'));
  });

  it('creates and advances a maintenance task', () => {
    renderWithProviders(<MaintenancePage/>);
    fireEvent.click(screen.getByRole('button', { name: /Create task/i }));
    expect(screen.getByText('New Maintenance Task')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText(/Reported Issue/i), {
      target: { value: 'Rotor 3 bearing rattle' },
    });
    fireEvent.click(screen.getByRole('button', { name: /Save Task/i }));
    expect(screen.getByText('Rotor 3 bearing rattle')).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole('button', { name: /Start task/i })[0]);
    expect(screen.getByRole('button', { name: /Complete/i })).toBeInTheDocument();
  });

  it('keeps settings status badges inside the settings surface', () => {
    renderWithProviders(<SettingsPage/>);
    expect(screen.getAllByText('Configured')).toHaveLength(1);
    expect(screen.getByText('Signed in')).toBeInTheDocument();
    expect(screen.getByText('Operator profile')).toBeInTheDocument();
    expect(screen.getByRole('radiogroup', { name: 'Theme' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Alert thresholds/i })).toBeInTheDocument();
  });

  it('renders replay controls and stored AI score overlay', async () => {
    renderWithProviders(<ReplayPage/>);
    const scrubber = await screen.findByRole('slider', { name: 'Replay progress' });
    expect(screen.getByText('Replay flight #7')).toBeInTheDocument();
    expect(screen.getByLabelText('Stored AI anomaly score timeline')).toBeInTheDocument();

    fireEvent.change(scrubber, { target: { value: '80' } });
    expect(scrubber).toHaveValue('80');
    expect(screen.getByText(/78\/100 \(anomaly\)/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Play replay' }));
    expect(screen.getByRole('button', { name: 'Pause replay' })).toBeInTheDocument();
  });
});

describe('application shell and route protection', () => {
  it('renders the shell navigation around a protected page', () => {
    renderWithProviders(<AppShell/>);
    expect(screen.getByText('DRONE-01')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Health' })).toBeInTheDocument();
    expect(screen.getByText('Test Pilot')).toBeInTheDocument();
    expect(screen.getByText('Account')).toBeInTheDocument();
  });
});

describe('AI insights panel, advisory notice, and feedback', () => {
  const base: AiBlock = {
    enabled: true, mode: 'shadow', status: 'ok', fallback_to_rules: false,
    model: { name: 'robust-z-baseline', version: '0.1', kind: 'statistical baseline (not a trained model)', trained_on: 'nothing', limits: ['a fault present from take-off becomes the baseline'] },
    score: 0.86, level: 'anomaly',
    top_features: [{ feature: 'vibration_g', value: 0.31, baseline: 0.05, z: 8.7 }],
    advisory: null,
    warmup_progress: null, updated_at: '2026-01-01T00:00:00Z', note: null, error: null,
  };

  it('shows the score, the reason, and what the model is', () => {
    render(<AiInsightsPanel ai={base} history={[0.1, 0.4, 0.86]} />);
    expect(screen.getByText('ANOMALY')).toBeInTheDocument();
    expect(screen.getByRole('meter', { name: /AI anomaly score 86/i })).toBeInTheDocument();
    expect(screen.getByText('Vibration (g)')).toBeInTheDocument();
    expect(screen.getByText(/8\.7σ above/)).toBeInTheDocument();
    expect(screen.getByText(/not a trained model/i)).toBeInTheDocument();
    expect(screen.getByText(/Rule alerts and the health score are unchanged/i)).toBeInTheDocument();
  });

  it('says it is learning during warm-up and shows no score', () => {
    render(<AiInsightsPanel ai={{ ...base, status: 'warming_up', fallback_to_rules: true, score: null, level: null, top_features: [], warmup_progress: 0.4 }} history={[]} />);
    expect(screen.getByText('LEARNING BASELINE 40%')).toBeInTheDocument();
    expect(screen.queryByRole('meter')).not.toBeInTheDocument();
  });

  it('falls back to rules visibly when data is stale or the AI is unavailable', () => {
    const { rerender } = render(<AiInsightsPanel ai={{ ...base, status: 'stale', fallback_to_rules: true, score: null, level: null, top_features: [] }} history={[]} />);
    expect(screen.getByText('RULES ONLY')).toBeInTheDocument();
    expect(screen.getByText(/Using rules only: telemetry is stale/i)).toBeInTheDocument();
    rerender(<AiInsightsPanel ai={null} history={[]} />);
    expect(screen.getByText(/Rules are in control/i)).toBeInTheDocument();
  });

  it('submits operator thumbs feedback with optional note', async () => {
    const onFeedback = vi.fn().mockResolvedValue(undefined);
    render(<AiInsightsPanel ai={base} history={[0.86]} onFeedback={onFeedback} />);
    fireEvent.change(screen.getByLabelText('Feedback note'), { target: { value: 'confirmed rattle' } });
    fireEvent.click(screen.getByRole('button', { name: 'Confirm AI reading' }));
    await waitFor(() => expect(onFeedback).toHaveBeenCalledWith('up', 'confirmed rattle'));
  });

  it('renders Early warning (AI) only in advisory mode', () => {
    const { rerender } = render(<AiAdvisoryNotice ai={base} />);
    expect(screen.queryByText('Early warning (AI)')).not.toBeInTheDocument();

    rerender(
      <AiAdvisoryNotice
        ai={{
          ...base,
          mode: 'advisory',
          advisory: {
            id: 'ai-early-warning',
            title: 'Early warning (AI)',
            severity: 'WARNING',
            level: 'anomaly',
            score: 0.86,
            top_features: base.top_features,
            model: 'iforest-v2',
          },
        }}
      />,
    );
    expect(screen.getByText('Early warning (AI)')).toBeInTheDocument();
    expect(screen.getByText(/never CRITICAL/i)).toBeInTheDocument();
  });
});
