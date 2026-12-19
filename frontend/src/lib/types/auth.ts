// Mirrors backend/app/auth/schemas.py.
export interface SessionState {
  authenticated: boolean;
  email: string | null;
  csrf_token: string | null;
  google_enabled: boolean;
  dev_login_enabled: boolean;
}
