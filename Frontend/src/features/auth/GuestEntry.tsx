import { useState, type FormEvent } from 'react';
import { useAuth } from '../../hooks/useAuth';
import { getErrorMessage } from '../../lib/errors';
import { getOrCreateDeviceId } from './device-id';
import { FormError } from './FormError';

export function GuestEntry({ onBack, backLabel }: { onBack: () => void; backLabel: string }) {
  const { signInAsGuest, status } = useAuth();
  const [name, setName] = useState('');
  const [error, setError] = useState<string | null>(null);
  const pending = status === 'loading';

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending || !name.trim()) return;
    setError(null);
    try {
      await signInAsGuest({ device_id: getOrCreateDeviceId(), name: name.trim() });
    } catch (err) {
      setError(getErrorMessage(err));
    }
  }

  return (
    <form className="auth-form" onSubmit={submit}>
      <h1 className="auth-form__title">What should we call you?</h1>
      <p className="auth-form__sub">
        A first name or nickname is fine. We’ll remember it for guest visits on this device.
      </p>
      <label className="auth-field">
        <span className="auth-field__label">Display name</span>
        <input className="auth-field__input" type="text" autoComplete="nickname"
          autoFocus required maxLength={60} value={name} onChange={e => setName(e.target.value)} />
      </label>
      <FormError message={error} />
      <button className="auth-form__submit" type="submit" disabled={pending || !name.trim()}>
        {pending ? 'Opening workspace…' : 'Continue as guest'}
      </button>
      <button className="auth-form__guest" type="button" disabled={pending} onClick={onBack}>
        {backLabel}
      </button>
    </form>
  );
}
