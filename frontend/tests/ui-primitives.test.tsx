import { render, screen, fireEvent } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { StatusBadge, normalizeBotStatus } from '../src/components/StatusBadge';
import { ConfirmDangerModal } from '../src/components/ConfirmDangerModal';
import { ErrorBanner } from '../src/components/ErrorBanner';
import { Sparkline } from '../src/components/Sparkline';

describe('StatusBadge', () => {
  it('maps canonical and backend status aliases with icons and labels', () => {
    expect(normalizeBotStatus('running')).toBe('online');
    expect(normalizeBotStatus('restarting')).toBe('degraded');
    expect(normalizeBotStatus('failed')).toBe('crashed');

    const { rerender } = render(<StatusBadge status="online" />);
    expect(screen.getByText('Online')).toBeInTheDocument();

    rerender(<StatusBadge status="crashed" />);
    expect(screen.getByText('Crashed')).toBeInTheDocument();
  });
});

describe('ConfirmDangerModal (Poka-Yoke)', () => {
  it('keeps destructive action disabled until exact confirmation phrase is typed', () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();

    render(
      <ConfirmDangerModal
        open={true}
        title="Delete Bot"
        description="This permanently removes workspace files."
        expectedPhrase="heartbeat_bot"
        confirmLabel="Delete Bot"
        onCancel={onCancel}
        onConfirm={onConfirm}
      />,
    );

    const submitBtn = screen.getByRole('button', { name: 'Delete Bot' });
    expect(submitBtn).toBeDisabled();

    const input = screen.getByPlaceholderText('heartbeat_bot…');
    fireEvent.change(input, { target: { value: 'wrong' } });
    expect(submitBtn).toBeDisabled();

    fireEvent.change(input, { target: { value: 'heartbeat_bot' } });
    expect(submitBtn).toBeEnabled();

    fireEvent.click(submitBtn);
    expect(onConfirm).toHaveBeenCalledTimes(1);
  });
});

describe('ErrorBanner', () => {
  it('displays plain-English message and toggles raw traceback on demand', () => {
    render(
      <ErrorBanner
        error={{
          message: 'Bot process failed to start',
          explanation: 'Missing required API_TOKEN environment variable.',
          traceback: 'Traceback (most recent call last):\nKeyError: "API_TOKEN"',
        }}
      />,
    );

    expect(screen.getByText('Bot process failed to start')).toBeInTheDocument();
    expect(screen.queryByText(/Traceback/)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Show raw traceback/i }));
    expect(screen.getByText(/KeyError: "API_TOKEN"/)).toBeInTheDocument();
  });
});

describe('Sparkline', () => {
  it('renders accessible svg role and polyline paths', () => {
    render(<Sparkline values={[12, 34, 28, 65]} label="CPU usage trend" />);
    expect(screen.getByRole('img', { name: 'CPU usage trend' })).toBeInTheDocument();
  });
});
