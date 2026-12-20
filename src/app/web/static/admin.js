"use strict";

const notice = document.getElementById("notice");

function show(message) {
  notice.textContent = message;
  notice.hidden = false;
}

document.addEventListener("htmx:beforeRequest", () => {
  notice.hidden = true;
});

// Failed requests return RFC 9457 problem details.
document.addEventListener("htmx:responseError", (event) => {
  let detail = null;
  try {
    detail = JSON.parse(event.detail.xhr.responseText).detail;
  } catch {
    // A reverse proxy may answer with something other than JSON.
  }
  show(detail || `The server answered with status ${event.detail.xhr.status}. Try again.`);
});

document.addEventListener("htmx:sendError", () => {
  show("The server cannot be reached. Check the connection and try again.");
});

const SCHEMES = ["http", "https", "socks5"];
const HOST_PORT = /^(\[[^\]]+\]|[^:[\]@]+):([0-9]{1,5})$/;
const COLON_CREDENTIALS = /^(\[[^\]]+\]|[^:[\]@]+):([0-9]{1,5})(?::([^:]+)(?::(.+))?)?$/;

// Malformed escapes stay as typed.
function decode(text) {
  return text.replace(/(?:%[0-9a-f]{2})+/gi, (escaped) => {
    try {
      return decodeURIComponent(escaped);
    } catch {
      return escaped;
    }
  });
}

// Accepts the same formats as parse_line in app/services/proxy_import.py.
function parseProxy(text, defaultScheme) {
  const separator = text.lastIndexOf("://");
  const hasScheme = separator !== -1;
  let scheme = (hasScheme && text.slice(0, separator).toLowerCase()) || defaultScheme;
  if (scheme === "socks5h") {
    scheme = "socks5";
  }
  if (!SCHEMES.includes(scheme)) {
    return null;
  }

  const rest = (hasScheme ? text.slice(separator + 3) : text).replace(/\/+$/, "");
  const at = rest.lastIndexOf("@");
  let match = at > 0 ? HOST_PORT.exec(rest.slice(at + 1)) : null;
  let username = "";
  let password = "";
  if (match) {
    const credentials = rest.slice(0, at);
    const colon = credentials.indexOf(":");
    username = colon === -1 ? credentials : credentials.slice(0, colon);
    password = colon === -1 ? "" : credentials.slice(colon + 1);
    if (hasScheme) {
      username = decode(username);
      password = decode(password);
    }
  } else {
    // An "@" may also belong to the password in host:port:user:pass.
    match = COLON_CREDENTIALS.exec(rest);
    if (!match) {
      return null;
    }
    username = match[3] || "";
    password = match[4] || "";
  }
  return { scheme, host: match[1].replace(/^\[|\]$/g, ""), port: match[2], username, password };
}

function formatProxy({ scheme, host, port, username, password }) {
  if (!host || !port) {
    return "";
  }
  const address = host.includes(":") && !host.startsWith("[") ? `[${host}]` : host;
  const secret = password ? `:${encodeURIComponent(password)}` : "";
  const credentials = username || secret ? `${encodeURIComponent(username)}${secret}@` : "";
  return `${scheme}://${credentials}${address}:${port}`;
}

function connectUrl(url) {
  const names = ["scheme", "host", "port", "username", "password"];
  const inputs = names.map((name) => [name, document.getElementById(name)]);

  // The server trims every value except the password.
  function refresh() {
    const values = inputs.map(([name, input]) => [name, name === "password" ? input.value : input.value.trim()]);
    url.value = formatProxy(Object.fromEntries(values));
    url.setCustomValidity("");
  }

  url.addEventListener("input", () => {
    const text = url.value.trim();
    const proxy = text ? parseProxy(text, document.getElementById("scheme").value) : null;
    url.setCustomValidity(text && !proxy ? "Enter scheme://user:password@host:port or host:port:user:password. The protocol must be HTTP, HTTPS, or SOCKS5." : "");
    if (proxy) {
      inputs.forEach(([name, input]) => {
        input.value = proxy[name];
      });
    }
  });
  inputs.forEach(([, input]) => input.addEventListener("input", refresh));

  refresh();
  document.getElementById("url-field").hidden = false;
}

const proxyUrl = document.getElementById("url");
if (proxyUrl) {
  connectUrl(proxyUrl);
}
