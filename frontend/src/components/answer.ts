import DOMPurify from "dompurify";
import { marked } from "marked";
import type { Citation, Outcome } from "../api";
import { COPY_ICON, el } from "../dom";
import { renderTrace } from "./trace";

const FORM_TYPES: Record<string, string> = { quarterly: "10-Q", annual: "10-K" };

function renderMarkdown(markdown: string): HTMLDivElement {
  const answer = el("div", "markdown");
  answer.innerHTML = DOMPurify.sanitize(marked.parse(markdown, { async: false }), { FORBID_TAGS: ["img"] });
  return answer;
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

export function renderOutcome(outcome: Outcome): Node[] {
  const steps = outcome.ok ? outcome.data.steps : outcome.steps;
  const usage = outcome.ok ? outcome.data.usage : outcome.usage;
  const nodes: Node[] = steps.length ? [renderTrace(steps, usage)] : [];
  if (!outcome.ok) return [...nodes, el("p", "error", outcome.message)];
  nodes.push(renderMarkdown(outcome.data.answer));
  const sources = renderSources(outcome.data.citations);
  if (sources) nodes.push(sources);
  nodes.push(renderActions(outcome.data.answer));
  return nodes;
}
