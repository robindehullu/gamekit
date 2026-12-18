/* The server's API (gamekit/dashboard.py): GET only. A failed request throws ApiError with the HTTP status and the
   server's message; nothing else is caught here. */
export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

export async function get(path) {
  let response;
  try {
    response = await fetch(path);
  } catch (e) {
    if (e instanceof TypeError) throw new ApiError(0, "cannot reach the dashboard server");
    throw e;
  }
  let body = null;
  try {
    body = await response.json();
  } catch (e) {
    if (!(e instanceof SyntaxError)) throw e;
  }
  if (!response.ok) throw new ApiError(response.status, body?.error ?? response.statusText);
  return body;
}
