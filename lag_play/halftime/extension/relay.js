// Passes what page.js copied to the extension, and asks every 10 seconds whether the scanner wants a fresh page.
const TAG = "slip-scanner-reader";
window.addEventListener("message", (event) => {
  if (event.source !== window || !event.data || event.data.tag !== TAG) return;
  try {
    chrome.runtime.sendMessage({ kind: event.data.kind, url: event.data.url, body: event.data.body });
  } catch (error) {}
});
setInterval(() => {
  try {
    chrome.runtime.sendMessage({ kind: "wanted" });
  } catch (error) {}
}, 10000);
