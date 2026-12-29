const PREFIX = "Ask me about ";
const TOPICS = [
  "Nvidia vs AMD quarterly revenue in 2025",
  "Microsoft's 2020 free cash flow",
  "Tesla's net income each quarter this year",
  "Coca-Cola vs PepsiCo net income has changed over the last 5 years",
  "energy sector revenue trends in 2026",
];

const state = { topic: 0, typed: 0, deleting: false };

function tick(input: HTMLTextAreaElement): void {
  const topic = TOPICS[state.topic];
  state.typed += state.deleting ? -1 : 1;
  input.placeholder = PREFIX + topic.slice(0, state.typed);
  let delay = state.deleting ? 30 : 70;
  if (!state.deleting && state.typed === topic.length) {
    state.deleting = true;
    delay = 1800;
  } else if (state.deleting && state.typed === 0) {
    state.deleting = false;
    state.topic = (state.topic + 1) % TOPICS.length;
    delay = 400;
  }
  window.setTimeout(tick, delay, input);
}

export function animatePlaceholder(input: HTMLTextAreaElement): void {
  if (!window.matchMedia("(prefers-reduced-motion: reduce)").matches) tick(input);
}
