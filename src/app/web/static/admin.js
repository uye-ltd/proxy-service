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
