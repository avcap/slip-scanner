// Hands the copied numbers to the half-time scanner on this computer, and shows the page of the game the
// scanner asks for in one Underdog tab. It talks to nothing else, and it never clicks, picks or places.
const HOME = "http://127.0.0.1:8765";
const PATHS = { lines: "/underdog", push: "/underdog-push", seen: "/seen" };
const SITES = ["https://*.underdogfantasy.com/*", "https://*.underdogsports.com/*"];

// Whether a tab shows a game's own page: this game's when an id is given, any game's when not.
function shows(tab, match) {
  try {
    const asked = new URL(tab.url).searchParams;
    if (asked.get("match_type") !== "Game" || !asked.has("match_id")) return false;
    return match === undefined || asked.get("match_id") === String(match);
  } catch (error) {
    return false;
  }
}

// Which Underdog tab shows the game (founder, 2026-12-21): a tab already on that game, which is reloaded.
// If none, a tab on another game's page. If none, the tab that asked. So once one tab is on a game page,
// that same tab is used from then on and the other Underdog tabs are left alone.
async function act(want, asker) {
  const say = (did, tab, to) =>
    fetch(HOME + "/did", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ did, tab: tab.url, to }),
    }).catch(() => {});
  if (!want.open) {
    if (want.reload) {
      await chrome.tabs.reload(asker.id);
      say("reload", asker);
    }
    return;
  }
  const tabs = (await chrome.tabs.query({ url: SITES })).sort((a, b) => a.id - b.id);
  const tab = tabs.find((t) => shows(t, want.match_id)) || tabs.find((t) => shows(t)) || asker;
  if (shows(tab, want.match_id)) {
    await chrome.tabs.reload(tab.id);
    say("reload", tab);
  } else {
    const to = new URL(tab.url).origin + want.open;
    await chrome.tabs.update(tab.id, { url: to });
    say("open", tab, to);
  }
}

chrome.runtime.onMessage.addListener((message, sender) => {
  if (message.kind === "wanted") {
    if (!sender.tab) return;
    fetch(HOME + "/wanted?v=" + encodeURIComponent(chrome.runtime.getManifest().version))
      .then((response) => response.json())
      .then((want) => act(want, sender.tab))
      .catch(() => {});
    return;
  }
  const path = PATHS[message.kind];
  if (!path) return;
  fetch(HOME + path, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-Page": message.url || "",
      "X-Tab": (sender.tab && sender.tab.url) || "",
    },
    body: message.body,
  }).catch(() => {});
});
