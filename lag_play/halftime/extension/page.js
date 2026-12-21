// Runs inside the Underdog page. It only copies what the page itself receives: it sends nothing to Underdog.
(() => {
  const TAG = "slip-scanner-reader";
  const WANTED = '"over_under_lines"';
  const whole = (url) => {
    try {
      return new URL(String(url), window.location.href).href;
    } catch (error) {
      return String(url);
    }
  };
  const plain = (url) => whole(url).split("?")[0];
  const pass = (kind, url, body) => window.postMessage({ tag: TAG, kind, url, body }, window.location.origin);
  const look = (url, text) => {
    if (typeof text !== "string" || !text.startsWith("{")) return;
    // A page of lines keeps its whole address: what follows the "?" says which game or sport it is of.
    if (text.includes(WANTED)) pass("lines", whole(url), text);
    else pass("seen", plain(url), JSON.stringify({ size: text.length, keys: text.slice(0, 400).match(/"[a-z_]+"(?=:)/g) || [] }));
  };

  const realFetch = window.fetch;
  window.fetch = async function (...args) {
    const response = await realFetch.apply(this, args);
    try {
      const url = response.url || (args[0] && args[0].url) || args[0];
      if (/json/.test(response.headers.get("content-type") || "")) response.clone().text().then((text) => look(url, text), () => {});
    } catch (error) {}
    return response;
  };

  const realOpen = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function (method, url, ...rest) {
    this.addEventListener("load", () => {
      try {
        if (this.responseType === "" || this.responseType === "text") look(url, this.responseText);
        else if (this.responseType === "json" && this.response) look(url, JSON.stringify(this.response));
      } catch (error) {}
    });
    return realOpen.call(this, method, url, ...rest);
  };

  // Live changes may arrive on a socket: pass on only the messages that are about lines.
  const RealSocket = window.WebSocket;
  window.WebSocket = function (url, protocols) {
    const socket = protocols === undefined ? new RealSocket(url) : new RealSocket(url, protocols);
    socket.addEventListener("message", (event) => {
      try {
        if (typeof event.data === "string" && event.data.includes("over_under")) pass("push", plain(url), event.data);
      } catch (error) {}
    });
    return socket;
  };
  window.WebSocket.prototype = RealSocket.prototype;
  for (const name of ["CONNECTING", "OPEN", "CLOSING", "CLOSED"]) window.WebSocket[name] = RealSocket[name];
})();
