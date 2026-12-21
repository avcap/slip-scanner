// Hands the copied numbers to the half-time scanner on this computer. It talks to nothing else.
const HOME = "http://127.0.0.1:8765";
const PATHS = { lines: "/underdog", push: "/underdog-push", seen: "/seen" };

chrome.runtime.onMessage.addListener((message, sender) => {
  if (message.kind === "wanted") {
    fetch(HOME + "/wanted")
      .then((response) => response.json())
      .then((answer) => {
        if (answer.reload && sender.tab) chrome.tabs.reload(sender.tab.id);
      })
      .catch(() => {});
    return;
  }
  const path = PATHS[message.kind];
  if (!path) return;
  fetch(HOME + path, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Page": message.url || "" },
    body: message.body,
  }).catch(() => {});
});
