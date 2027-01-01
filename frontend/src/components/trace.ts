import type { Step, Usage } from "../api";
import { CHEVRON_ICON, el } from "../dom";
import { renderResultTable } from "./result-table";

const TOOL_LABELS: Record<string, string> = {
  query_database: "Queried the financial metrics",
  table_rag: "Searched the filings and metrics",
  list_available_filings: "Checked which filings are loaded",
  acquire_filing: "Fetched a filing from SEC EDGAR",
  get_fourth_quarter: "Derived the fourth quarter from the annual report",
};

function renderStep(step: Step): HTMLDetailsElement {
  const details = el("details", "step");
  const summary = details.appendChild(el("summary"));
  summary.insertAdjacentHTML("afterbegin", CHEVRON_ICON);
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
  if (Array.isArray(result.rows)) body.append(renderResultTable(result.rows, result.truncated === true));
  if (typeof result.answer === "string") body.append(el("blockquote", "", result.answer));
  if (Array.isArray(result.missing) && result.missing.length) {
    const missing = result.missing.map((m: { ticker: string; year: number; quarter: number }) => `${m.ticker} Q${m.quarter} ${m.year}`);
    body.append(el("p", "step-note", `Not loaded: ${missing.join(", ")}`));
  }

  const raw = body.appendChild(el("details", "raw"));
  raw.append(el("summary", "", "Raw result"), el("pre", "", JSON.stringify(result, null, 2)));
  return details;
}

export function renderTrace(steps: Step[], usage: Usage | null): HTMLDetailsElement {
  const trace = el("details", "tools");
  const summary = trace.appendChild(el("summary"));
  const tokens = usage ? `, ${(usage.input_tokens + usage.output_tokens).toLocaleString("en-US")} tokens` : "";
  summary.append(el("span", "", `Used ${steps.length} ${steps.length === 1 ? "tool" : "tools"}${tokens}`));
  summary.insertAdjacentHTML("beforeend", CHEVRON_ICON);
  const list = trace.appendChild(el("div", "tools-list"));
  for (const step of steps) list.append(renderStep(step));
  return trace;
}
