# web layer

The admin interface: server-rendered Jinja2 pages with HTMX, served under `/admin`.

- `router.py` combines the sections and redirects `/` to the proxy list; `proxies.py`, `groups.py`, and `consumers.py` (shown as "Services") hold the pages. They call the same use cases as the API and never import infrastructure modules.
- `rendering.py`: `render()` adds the page security headers; `PageRoute` shows errors as HTML, while HTMX requests get problem details that `static/admin.js` displays.
- `security.py`: `require_same_origin` rejects changes requested by other sites. Every section router is included with it.
- `forms.py`: `FormValues` reads and validates forms. Do not declare `Form()` parameters: FastAPI validation errors echo submitted values, including passwords.
- Never put a proxy password into a template context value that is rendered. `tests/web/test_admin.py` checks every page.
- Pages work under a CSP without inline scripts and styles: keep JavaScript in `static/admin.js`, CSS in `static/admin.css`, and do not use `hx-on` or `style` attributes.
- The URL field of the proxy form is filled and read only by `static/admin.js`. It has no `name`, so the password is submitted once and never rendered back. Its parser follows `parse_line` in `src/app/services/proxy_import.py`; change them together.
- Creating and editing use plain form posts with a redirect. HTMX handles filtering and the row actions, which return `proxy_row.html`.
- `static/htmx-<version>.min.js` is vendored from the `htmx.org` npm package. To update it, replace the file and its name in `templates/base.html`.
- `static/sofia-sans-<subset>-<version>.woff2` are vendored from the `@fontsource-variable/sofia-sans` npm package (OFL; keep `sofia-sans-LICENSE.txt`). To update them, replace the files, their names and the `unicode-range` values in `static/admin.css`.

## Decisions

- The interface looks like a metro map: a group is a line and its proxies are stations. `line_class` in `rendering.py` picks one of eight colors from the gateway port; keep `LINE_COLORS` and the `.line-N` classes in step. A group without a port is neutral.
- The proxy list shows each proxy once: under the filtered group, or else under its first group. Row actions pass that group as `line`, so the returned row keeps its place and its "Also in" column.
- Color is rationed. A line color appears only on the line, on the port number and on the dot before a group name; red means a problem; yellow belongs to the page band and the train of a running check. Color is never the only signal.
- Circles are stations. Fields, buttons and signs share one corner radius and one height. Row actions stay plain text so that the data stands out.
- The interface has no login: access is limited by the network (see [deployment](../../../../deployment.md)).
- Proxy passwords leave the service only as logins to the proxies; neither the interface nor the API shows them.
