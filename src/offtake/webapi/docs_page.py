"""The interactive API documentation page (adopt-fastapi-stack, api-docs spec).

Self-contained HTML — no CDN, no external fonts, no network beyond the
same-origin ``/api/openapi.json`` it renders and the API calls it offers
("try it" runs against the live surface with the browser's own session).
Offline/self-hosted posture: design D4.
"""

from __future__ import annotations

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Offtake control plane API</title>
<style>
  :root { color-scheme: light dark; }
  body { font: 14px/1.5 system-ui, sans-serif; margin: 0; }
  header { padding: 1rem 1.25rem; border-bottom: 1px solid #8884; }
  header h1 { margin: 0; font-size: 1.1rem; }
  header p { margin: .25rem 0 0; opacity: .7; }
  main { max-width: 60rem; margin: 0 auto; padding: 1rem 1.25rem 4rem; }
  details.op { border: 1px solid #8884; border-radius: .5rem; margin: .5rem 0; }
  details.op summary { cursor: pointer; padding: .6rem .75rem; display: flex; gap: .75rem; align-items: baseline; }
  details.op[open] summary { border-bottom: 1px solid #8884; }
  .m { font-weight: 700; font-size: .75rem; padding: .1rem .4rem; border-radius: .3rem; min-width: 3.4rem; text-align: center; }
  .m.get { background: #2f6f3e33; } .m.post { background: #2d5bd733; }
  .m.put, .m.delete { background: #a4671c33; } .m.head, .m.options { background: #6663; }
  code.path { font-size: .95rem; }
  .panel { padding: .75rem; display: grid; gap: .75rem; }
  .panel h4 { margin: 0 0 .25rem; font-size: .8rem; text-transform: uppercase; opacity: .7; }
  pre { margin: 0; padding: .6rem; background: #8881; border-radius: .4rem; overflow: auto; font-size: .8rem; }
  .params { display: grid; gap: .4rem; }
  .params label { display: grid; grid-template-columns: 12rem 1fr; gap: .5rem; align-items: center; font-size: .85rem; }
  input, textarea { font: inherit; padding: .3rem .45rem; border: 1px solid #8886; border-radius: .35rem; background: transparent; color: inherit; }
  textarea { min-height: 4.5rem; font-family: ui-monospace, monospace; }
  button { font: inherit; padding: .35rem .8rem; border: 1px solid #8886; border-radius: .4rem; background: #8881; color: inherit; cursor: pointer; }
  .status { font-weight: 700; }
  .err { color: #c33; }
</style>
</head>
<body>
<header>
  <h1>Offtake control plane API</h1>
  <p>Generated from the routes serving this deployment — <a href="/api/openapi.json">openapi.json</a></p>
</header>
<main id="ops">Loading…</main>
<script>
const esc = (value) => String(value).replace(/[&<>"]/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const schemaText = (schema) => schema ? JSON.stringify(schema, null, 2) : "";

fetch("/api/openapi.json").then((r) => r.json()).then((doc) => {
  const ops = [];
  for (const [path, item] of Object.entries(doc.paths)) {
    for (const [method, op] of Object.entries(item)) ops.push({ path, method, op });
  }
  ops.sort((a, b) => a.path.localeCompare(b.path) || a.method.localeCompare(b.method));
  const root = document.getElementById("ops");
  root.textContent = "";
  for (const { path, method, op } of ops) root.appendChild(render(path, method, op));
});

function render(path, method, op) {
  const details = document.createElement("details");
  details.className = "op";
  const summary = document.createElement("summary");
  const badge = document.createElement("span");
  badge.className = "m " + method;
  badge.textContent = method.toUpperCase();
  const code = document.createElement("code");
  code.className = "path";
  code.textContent = path;
  const desc = document.createElement("span");
  desc.textContent = op.summary || op.description || "";
  desc.style.opacity = ".7";
  summary.append(badge, code, desc);
  details.appendChild(summary);

  const panel = document.createElement("div");
  panel.className = "panel";
  const params = (op.parameters || []).filter((p) => p.in === "path" || p.in === "query");
  if (params.length) {
    const box = document.createElement("div");
    box.className = "params";
    const h = document.createElement("h4");
    h.textContent = "Parameters";
    box.appendChild(h);
    for (const p of params) {
      const label = document.createElement("label");
      const name = document.createElement("span");
      name.textContent = p.name + (p.required ? " *" : "");
      const input = document.createElement("input");
      input.dataset.param = p.name;
      input.dataset.where = p.in;
      input.placeholder = p.in === "path" ? "{ " + p.name + " }" : "query value";
      label.append(name, input);
      box.appendChild(label);
    }
    panel.appendChild(box);
  }
  const ok = Object.entries(op.responses || {}).find(([code]) => code.startsWith("2"));
  const okSchema = ok && ok[1].content && ok[1].content["application/json"];
  panel.appendChild(section("Response", schemaText(okSchema && okSchema.schema) || "(no JSON body)"));
  if (op.requestBody) {
    const bodySchema = op.requestBody.content["application/json"].schema;
    panel.appendChild(section("Request body", schemaText(bodySchema)));
  }
  panel.appendChild(tryIt(path, method, op, params));
  details.appendChild(panel);
  return details;
}

function section(title, text) {
  const wrap = document.createElement("div");
  const h = document.createElement("h4");
  h.textContent = title;
  const pre = document.createElement("pre");
  pre.textContent = text;
  wrap.append(h, pre);
  return wrap;
}

function tryIt(path, method, op, params) {
  const wrap = document.createElement("div");
  const h = document.createElement("h4");
  h.textContent = "Try it";
  wrap.appendChild(h);
  let body = null;
  if (op.requestBody) {
    body = document.createElement("textarea");
    body.placeholder = "{ }";
    wrap.appendChild(body);
  }
  const row = document.createElement("div");
  row.style.display = "flex";
  row.style.gap = ".75rem";
  row.style.alignItems = "center";
  const button = document.createElement("button");
  button.textContent = "Send " + method.toUpperCase();
  const status = document.createElement("span");
  status.className = "status";
  row.append(button, status);
  wrap.appendChild(row);
  const out = document.createElement("pre");
  out.textContent = "";
  wrap.appendChild(out);
  button.addEventListener("click", () => {
    let url = path;
    const query = new URLSearchParams();
    for (const input of wrap.parentElement.querySelectorAll("input[data-param]")) {
      const value = input.value || "";
      if (input.dataset.where === "path") url = url.replace("{" + input.dataset.param + "}", encodeURIComponent(value));
      else if (value) query.set(input.dataset.param, value);
    }
    const search = query.toString();
    const init = { method: method.toUpperCase(), credentials: "same-origin" };
    if (body) {
      init.headers = { "Content-Type": "application/json" };
      init.body = body.value || "{}";
    }
    status.textContent = "…";
    status.classList.remove("err");
    fetch(url + (search ? "?" + search : ""), init)
      .then(async (response) => {
        const text = await response.text();
        status.textContent = response.status + " " + response.statusText;
        status.classList.toggle("err", !response.ok);
        try { out.textContent = JSON.stringify(JSON.parse(text), null, 2); }
        catch { out.textContent = text; }
      })
      .catch((error) => {
        status.textContent = "failed";
        status.classList.add("err");
        out.textContent = String(error);
      });
  });
  return wrap;
}
</script>
</body>
</html>
"""
