export function apiFetch(path: string, init: RequestInit = {}) {
  return fetch(`${process.env.NEXT_PUBLIC_API_URL}${path}`, {
    ...init,
    headers: { "ngrok-skip-browser-warning": "true", ...(init.headers || {}) },
  });
}