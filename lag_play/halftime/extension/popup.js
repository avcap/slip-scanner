const HOME = "http://127.0.0.1:8765";
const state = document.getElementById("state");
const games = document.getElementById("games");
const said = document.getElementById("said");

function scan(game) {
  said.textContent = "Scanning " + game + "… about 1 credit for each stat type.";
  fetch(HOME + "/scan", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ game }) })
    .then((response) => response.json())
    .then((answer) => (said.textContent = answer.said))
    .catch(() => (said.textContent = "The scanner did not answer."));
}

fetch(HOME + "/status")
  .then((response) => response.json())
  .then((status) => {
    state.textContent =
      "Scanner is running. Underdog was last copied " + status.underdog_age + ". Credits used: " + status.credits + ".";
    if (!status.games.length) games.textContent = "No game is being played right now.";
    for (const game of status.games) {
      const row = document.createElement("div");
      row.className = "game";
      const label = document.createElement("span");
      label.textContent = game.name + " (" + game.state + ")";
      const button = document.createElement("button");
      button.textContent = "Scan now";
      button.addEventListener("click", () => scan(game.name));
      row.append(label, button);
      games.append(row);
    }
  })
  .catch(() => {
    state.textContent = "The scanner is not running on this computer. Start it with scripts/halftime.sh.";
  });
