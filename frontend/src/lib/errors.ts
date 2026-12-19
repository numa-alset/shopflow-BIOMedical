import axios from "axios";

/** A short, user-facing message for a failed request. Never echoes stack traces. */
export function apiErrorMessage(error: unknown, fallback = "Something went wrong. Please try again.") {
  if (axios.isAxiosError(error)) {
    if (!error.response) return "The server could not be reached. Check that the backend is running.";
    const { status, data } = error.response;
    if (status === 403) return "Your role can't do this. Ask a shop owner or admin.";
    if (status === 429) return "Too many requests. Wait a moment and try again.";
    if (data && typeof data === "object") {
      const body = data as Record<string, unknown>;
      for (const key of ["detail", "error", "non_field_errors", "minimum_stock", "domain", "name"]) {
        const value = body[key];
        if (typeof value === "string") return value;
        if (Array.isArray(value) && typeof value[0] === "string") return value[0];
      }
    }
    if (status >= 500) return "The server had a problem. Try again in a moment.";
  }
  return fallback;
}

export function httpStatus(error: unknown) {
  return axios.isAxiosError(error) ? error.response?.status : undefined;
}
