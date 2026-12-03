// The error types the API client throws, apart from the client (and out of api/) so a screen that only needs to recognise one (the form
// helpers, the debounced request) doesn't pull in the client and the book paths with it (the setup window's bundle).

export class ApiError extends Error {
  status: number;
  /** The parsed JSON error body, when there was one: spec 8's 503 carries `last_saved`, a 409 carries `setup`. */
  body: unknown;
  constructor(status: number, message: string, body: unknown = null) {
    super(message);
    this.status = status;
    this.body = body;
  }
}

/** True for the rejection of a request whose AbortSignal fired: a superseded request, never an error to show. */
export function isAbort(e: unknown): boolean {
  return typeof e === 'object' && e !== null && (e as { name?: unknown }).name === 'AbortError';
}
