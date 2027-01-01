import { el } from "../dom";

const NUMERIC = /^-?\d+(\.\d+)?$/;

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

export function renderResultTable(rows: Record<string, unknown>[], truncated: boolean): HTMLElement {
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
