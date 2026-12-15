/// <reference types="vite/client" />
import { useEffect, useState, type ReactNode } from 'react';
import { message } from './api';
import type { useSession } from './session';
import type { Session } from './types';

/** Solo la compilación de la demo pública define esta variable. */
export const demoMode = import.meta.env.VITE_DEMO_MODE === 'true';

const MAX_SESSION_MS = 15 * 60 * 1000;
const MAX_HIDDEN_MS = 60 * 1000;
const roles = [
  { role: 'owner', label: 'Entrar como dueño', detail: 'Mapa, alertas, collares, equipo y reportes' },
  { role: 'veterinarian', label: 'Entrar como veterinario', detail: 'Fichas y agenda sanitaria' },
  { role: 'worker', label: 'Entrar como trabajador', detail: 'Lo que necesita en terreno' },
] as const;

/** Desmonta la aplicación cuando nadie la usa, para no mantener encendido el servidor gratuito. */
export function DemoSession({ children }: { children: ReactNode }) {
  const [paused, setPaused] = useState(false);
  useEffect(() => {
    if (paused) return;
    const pause = () => setPaused(true);
    const session = setTimeout(pause, MAX_SESSION_MS);
    let hidden: ReturnType<typeof setTimeout> | undefined;
    const visibility = () => {
      clearTimeout(hidden);
      if (document.visibilityState === 'hidden') hidden = setTimeout(pause, MAX_HIDDEN_MS);
    };
    document.addEventListener('visibilitychange', visibility);
    return () => {
      clearTimeout(session);
      clearTimeout(hidden);
      document.removeEventListener('visibilitychange', visibility);
    };
  }, [paused]);
  if (paused) return <main className="demo-paused">
    <h1>Demo en pausa</h1>
    <p>La detuvimos porque llevaba un rato abierta. Los datos pueden haber vuelto al inicio.</p>
    <button type="button" className="button primary" onClick={() => setPaused(false)}>Continuar</button>
  </main>;
  return <>{children}</>;
}

export function DemoAccess({ login, onLogin }: {
  login: ReturnType<typeof useSession>['login']; onLogin: (session: Session) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function enter(role: typeof roles[number]['role']) {
    setBusy(true);
    setError('');
    try {
      const result = await login({ role });
      if (!('mfa_required' in result)) onLogin(result);
    } catch (cause) { setError(`${message(cause)} Espera unos segundos e intenta de nuevo.`); setBusy(false); }
  }
  return <div className="demo-access">
    {roles.map(({ role, label, detail }) => <button key={role} type="button" className={`button ${role === 'owner' ? 'primary' : 'secondary'}`} disabled={busy} onClick={() => void enter(role)}>
      <span><strong>{label}</strong><small>{detail}</small></span>
    </button>)}
    {error && <p className="demo-error" role="alert">{error}</p>}
    <p>Proyecto de título con 70 animales y collares simulados. Puedes cambiar o borrar lo que quieras, pero no ingreses datos reales: otros visitantes pueden verlos.</p>
  </div>;
}
