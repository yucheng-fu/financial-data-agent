export interface Citation {
  ticker: string;
  reporting_year: number;
  reporting_quarter: number;
  period_type: string;
  accession_number: string | null;
  chunk_index: number | null;
  heading_path: string | null;
}

export interface Step {
  tool: string;
  arguments: Record<string, unknown>;
  result: Record<string, unknown>;
}

export interface Usage {
  input_tokens: number;
  output_tokens: number;
}

export interface ChatResponse {
  answer: string;
  citations: Citation[];
  steps: Step[];
  usage: Usage;
}

export type Outcome =
  | { ok: true; data: ChatResponse }
  | { ok: false; message: string; steps: Step[]; usage: Usage | null };

const API_URL = import.meta.env.VITE_API_URL;

export async function ask(message: string): Promise<Outcome> {
  let response: Response;
  try {
    response = await fetch(`${API_URL}/api/v1/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message }),
    });
  } catch {
    return { ok: false, message: "Couldn't reach the API. Check that it is running and allows this origin.", steps: [], usage: null };
  }
  const body = await response.json().catch(() => null);
  if (response.ok) return { ok: true, data: body as ChatResponse };
  const detail = body?.detail;
  if (response.status === 429) {
    return { ok: false, message: "The demo has used its model quota for now. Try again later.", steps: [], usage: null };
  }
  if (detail && typeof detail === "object" && "message" in detail) {
    return { ok: false, message: String(detail.message), steps: detail.steps ?? [], usage: detail.usage ?? null };
  }
  const reason = typeof detail === "string" ? detail : `The API answered with status ${response.status}.`;
  return { ok: false, message: reason, steps: [], usage: null };
}
