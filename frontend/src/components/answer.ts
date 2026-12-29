import DOMPurify from "dompurify";
import { marked } from "marked";
import type { Citation, Outcome } from "../api";
import { COPY_ICON, EXTERNAL_ICON, el } from "../dom";
import { renderTrace } from "./trace";

const FORM_TYPES: Record<string, string> = { quarterly: "10-Q", annual: "10-K" };

function renderMarkdown(markdown: string): HTMLDivElement {
  const answer = el("div", "markdown");
  answer.innerHTML = DOMPurify.sanitize(marked.parse(markdown, { async: false }), { FORBID_TAGS: ["img"] });
  return answer;
}

function filingUrl(c: Citation): string {
  return `/api/v1/filings/${encodeURIComponent(c.ticker)}/${c.reporting_year}/${c.reporting_quarter}/${c.period_type}`;
}

function renderSource(c: Citation): HTMLAnchorElement {
  const form = FORM_TYPES[c.period_type] ?? c.period_type;
  const filed = `filed Q${c.reporting_quarter} ${c.reporting_year}`;
  const link = el("a", "source");
  link.href = filingUrl(c);
  link.target = "_blank";
  link.rel = "noopener";
  link.append(el("strong", "", c.ticker), form, el("span", "source-filed", `· ${filed}`));
  link.insertAdjacentHTML("beforeend", EXTERNAL_ICON);
  link.setAttribute("aria-label", `Open ${c.ticker} ${form}, ${filed} (new tab)`);
  if (c.heading_path) link.title = `Cited section: ${c.heading_path}`;
  return link;
}

function renderSources(citations: Citation[]): HTMLElement | null {
  const sources = new Map<string, Citation>();
  for (const c of citations) {
    const key = filingUrl(c);
    if (!sources.has(key)) sources.set(key, c);
  }
  if (sources.size === 0) return null;
  const section = el("section", "sources");
  section.append(el("h2", "sources-title", "Sources"));
  const list = section.appendChild(el("ul"));
  for (const c of sources.values()) list.appendChild(el("li")).append(renderSource(c));
  return section;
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
