import { ask } from "./api";
import { renderOutcome } from "./components/answer";
import { el } from "./dom";
import { startHint, stopHint } from "./typing-hint";
import "./style.css";

const form = document.querySelector<HTMLFormElement>("#ask")!;
const input = document.querySelector<HTMLTextAreaElement>("#question")!;
const submit = form.querySelector<HTMLButtonElement>("button[type=submit]")!;
const thread = document.querySelector<HTMLDivElement>("#thread")!;
const starters = document.querySelector<HTMLUListElement>("#starters")!;
const newChat = document.querySelector<HTMLButtonElement>("#new-chat")!;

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
  stopHint(input);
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
  startHint(input);
  input.value = "";
  input.focus();
}

form.addEventListener("submit", handleSubmit);
input.addEventListener("keydown", handleKeydown);
starters.addEventListener("click", handleStarter);
newChat.addEventListener("click", handleNewChat);
startHint(input);
