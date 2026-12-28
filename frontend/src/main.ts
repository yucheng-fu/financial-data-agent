import DOMPurify from "dompurify";
import { marked } from "marked";
import "./style.css";

interface Citation {
  ticker: string;
  reporting_year: number;
  reporting_quarter: number;
  period_type: string;
  accession_number: string | null;
  chunk_index: number | null;
  heading_path: string | null;
}

interface Step {
  tool: string;
  arguments: Record<string, unknown>;
  result: Record<string, unknown>;
}

interface Usage {
  input_tokens: number;
  output_tokens: number;
}

interface ChatResponse {
  answer: string;
  citations: Citation[];
  steps: Step[];
  usage: Usage;
}

type Outcome = { ok: true; data: ChatResponse } | { ok: false; message: string; steps: Step[]; usage: Usage | null };

const API_URL = import.meta.env.VITE_API_URL;
const FORM_TYPES: Record<string, string> = { quarterly: "10-Q", annual: "10-K" };
const TOOL_LABELS: Record<string, string> = {
  query_database: "Queried the financial metrics",
  table_rag: "Searched the filings and metrics",
  list_available_filings: "Checked which filings are loaded",
  acquire_filing: "Fetched a filing from SEC EDGAR",
  get_fourth_quarter: "Derived the fourth quarter from the annual report",
};
const NUMERIC = /^-?\d+(\.\d+)?$/;
const CHEVRON =
  '<svg class="chevron" viewBox="0 0 20 20" width="14" height="14" aria-hidden="true"><path d="M7 5l5 5-5 5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>';
const COPY_ICON =
  '<svg viewBox="0 0 20 20" width="16" height="16" aria-hidden="true"><rect x="7" y="7" width="9" height="9" rx="2" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M13 4.5H6A1.5 1.5 0 0 0 4.5 6v7" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>';

const form = document.querySelector<HTMLFormElement>("#ask")!;
const input = document.querySelector<HTMLTextAreaElement>("#question")!;
const submit = form.querySelector<HTMLButtonElement>("button[type=submit]")!;
const thread = document.querySelector<HTMLDivElement>("#thread")!;
const starters = document.querySelector<HTMLUListElement>("#starters")!;
const newChat = document.querySelector<HTMLButtonElement>("#new-chat")!;

function el<K extends keyof HTMLElementTagNameMap>(tag: K, className = "", text?: string): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

async function ask(message: string): Promise<Outcome> {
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

function formatCell(value: unknown): { text: string; numeric: boolean; negative: boolean } {
  if (value === null || value === undefined) return { text: "", numeric: false, negative: false };
  if (typeof value !== "number" && !(typeof value === "string" && NUMERIC.test(value))) {
    return { text: typeof value === "object" ? JSON.stringify(value) : String(value), numeric: false, negative: false };
  }
  const number = Number(value);
  const magnitude = Math.abs(number);
  const text = magnitude >= 10000 ? magnitude.toLocaleString("en-US", { maximumFractionDigits: 4 }) : String(magnitude);
  return { text: number < 0 ? `(${text})` : text, numeric: true, negative: number < 0 };
}

function renderRows(rows: Record<string, unknown>[], truncated: boolean): HTMLElement {
  if (rows.length === 0) return el("p", "step-note", "No rows matched.");
  const wrap = el("div", "table-wrap");
  const table = el("table");
  table.append(el("caption", "", `${rows.length} ${rows.length === 1 ? "row" : "rows"}${truncated ? ", more were cut off" : ""}`));
  const columns = Object.keys(rows[0]);
  const head = el("tr");
  for (const column of columns) head.append(el("th", formatCell(rows[0][column]).numeric ? "num" : "", column));
  table.appendChild(el("thead")).append(head);
  const body = table.appendChild(el("tbody"));
  for (const row of rows) {
    const tr = body.appendChild(el("tr"));
    for (const column of columns) {
      const cell = formatCell(row[column]);
      tr.append(el("td", [cell.numeric && "num", cell.negative && "neg"].filter(Boolean).join(" "), cell.text));
    }
  }
  wrap.append(table);
  return wrap;
}

function renderStep(step: Step): HTMLDetailsElement {
  const details = el("details", "step");
  const summary = details.appendChild(el("summary"));
  summary.insertAdjacentHTML("afterbegin", CHEVRON);
  summary.append(el("span", "", TOOL_LABELS[step.tool] ?? step.tool), el("code", "", step.tool));
  const body = details.appendChild(el("div", "step-body"));

  const { sql, ...rest } = step.arguments;
  if (typeof sql === "string") body.appendChild(el("pre", "sql")).append(el("code", "", sql));
  const args = Object.entries(rest);
  if (args.length) {
    const list = body.appendChild(el("dl", "args"));
    for (const [key, value] of args) list.append(el("dt", "", key), el("dd", "", typeof value === "string" ? value : JSON.stringify(value)));
  }

  const { result } = step;
  if (typeof result.error === "string") body.append(el("p", "step-error", result.error));
  if (Array.isArray(result.rows)) body.append(renderRows(result.rows, result.truncated === true));
  if (typeof result.answer === "string") body.append(el("blockquote", "", result.answer));
  if (Array.isArray(result.missing) && result.missing.length) {
    const missing = result.missing.map((m: { ticker: string; year: number; quarter: number }) => `${m.ticker} Q${m.quarter} ${m.year}`);
    body.append(el("p", "step-note", `Not loaded: ${missing.join(", ")}`));
  }

  const raw = body.appendChild(el("details", "raw"));
  raw.append(el("summary", "", "Raw result"), el("pre", "", JSON.stringify(result, null, 2)));
  return details;
}

function renderTrace(steps: Step[], usage: Usage | null): HTMLDetailsElement {
  const trace = el("details", "tools");
  const summary = trace.appendChild(el("summary"));
  const tokens = usage ? `, ${(usage.input_tokens + usage.output_tokens).toLocaleString("en-US")} tokens` : "";
  summary.append(el("span", "", `Used ${steps.length} ${steps.length === 1 ? "tool" : "tools"}${tokens}`));
  summary.insertAdjacentHTML("beforeend", CHEVRON);
  const list = trace.appendChild(el("div", "tools-list"));
  for (const step of steps) list.append(renderStep(step));
  return trace;
}

function renderSources(citations: Citation[]): HTMLUListElement | null {
  const labels = new Map<string, string>();
  for (const c of citations) {
    const label = `${c.ticker} ${FORM_TYPES[c.period_type] ?? c.period_type}, Q${c.reporting_quarter} ${c.reporting_year}`;
    if (!labels.has(label)) labels.set(label, c.heading_path ?? "");
  }
  if (labels.size === 0) return null;
  const list = el("ul", "sources");
  list.setAttribute("aria-label", "Sources");
  for (const [label, heading] of labels) {
    const item = list.appendChild(el("li", "", label));
    if (heading) item.title = heading;
  }
  return list;
}

function renderActions(answer: string): HTMLDivElement {
  const actions = el("div", "actions");
  const copy = actions.appendChild(el("button", "icon-button"));
  copy.type = "button";
  copy.dataset.answer = answer;
  copy.setAttribute("aria-label", "Copy answer");
  copy.title = "Copy";
  copy.innerHTML = COPY_ICON;
  copy.addEventListener("click", handleCopy);
  return actions;
}

function renderOutcome(outcome: Outcome): Node[] {
  const steps = outcome.ok ? outcome.data.steps : outcome.steps;
  const usage = outcome.ok ? outcome.data.usage : outcome.usage;
  const nodes: Node[] = steps.length ? [renderTrace(steps, usage)] : [];
  if (!outcome.ok) return [...nodes, el("p", "error", outcome.message)];
  const answer = el("div", "markdown");
  answer.innerHTML = DOMPurify.sanitize(marked.parse(outcome.data.answer, { async: false }), { FORBID_TAGS: ["img"] });
  nodes.push(answer);
  const sources = renderSources(outcome.data.citations);
  if (sources) nodes.push(sources);
  nodes.push(renderActions(outcome.data.answer));
  return nodes;
}

function updatePending(pending: HTMLElement, started: number): void {
  pending.textContent = `Working… ${Math.round((Date.now() - started) / 1000)} s`;
}

function setBusy(busy: boolean): void {
  submit.disabled = busy;
  newChat.disabled = busy;
}

async function handleSubmit(event: SubmitEvent): Promise<void> {
  event.preventDefault();
  const message = input.value.trim();
  if (!message || submit.disabled) return;

  document.body.classList.add("started");
  const turn = thread.appendChild(el("article", "turn"));
  turn.append(el("p", "user-bubble", message));
  const reply = turn.appendChild(el("div", "reply"));
  const pending = reply.appendChild(el("p", "pending"));
  const started = Date.now();
  updatePending(pending, started);
  const timer = window.setInterval(updatePending, 1000, pending, started);
  input.value = "";
  setBusy(true);
  turn.scrollIntoView({ block: "start" });

  const outcome = await ask(message);
  window.clearInterval(timer);
  pending.replaceWith(...renderOutcome(outcome));
  setBusy(false);
  input.focus();
}

function handleKeydown(event: KeyboardEvent): void {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    form.requestSubmit();
  }
}

function handleStarter(event: MouseEvent): void {
  const button = (event.target as HTMLElement).closest("button");
  if (!button) return;
  input.value = button.textContent ?? "";
  form.requestSubmit();
}

function handleNewChat(): void {
  thread.replaceChildren();
  document.body.classList.remove("started");
  input.value = "";
  input.focus();
}

async function handleCopy(event: MouseEvent): Promise<void> {
  const button = event.currentTarget as HTMLButtonElement;
  await navigator.clipboard.writeText(button.dataset.answer ?? "");
  button.title = "Copied";
  button.classList.add("copied");
  window.setTimeout(resetCopy, 2000, button);
}

function resetCopy(button: HTMLButtonElement): void {
  button.title = "Copy";
  button.classList.remove("copied");
}

form.addEventListener("submit", handleSubmit);
input.addEventListener("keydown", handleKeydown);
starters.addEventListener("click", handleStarter);
newChat.addEventListener("click", handleNewChat);
