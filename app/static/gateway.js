"use strict";
/* Conexión directa por LAN + redirección: MAGI llega a un MikroTik «de acceso» y por él a otros routers.
   Usa `$`, `esc`, `api`, `toast` de app.js. */

let GW = { sel: null, magi: {}, script: null };

async function renderGateway() {
  const box = $("#gatewayBox");
  if (!box) return;
  try {
    const d = await api("/api/gateways");
    // Los routers de acceso son los que ya tienen vínculos más los candidatos (los que no son «de abajo»).
    const ids = new Set(d.routers.map((r) => r.id));
    const withLinks = new Map();
    for (const l of d.links) if (!withLinks.has(l.gateway_id)) withLinks.set(l.gateway_id, l.gateway);
    for (const [id, name] of withLinks) if (!ids.has(id)) d.routers.push({ id, name, host: "", port: 8728 });
    if (!d.routers.length) {
      box.innerHTML = '<p class="muted">Primero conectá al menos un MikroTik (el de acceso) en «Conectar un MikroTik nuevo».</p>';
      return;
    }
    if (GW.sel == null || !d.routers.find((r) => r.id === GW.sel)) GW.sel = d.routers[0].id;
    GW.magi = { ...GW.magi, ...Object.fromEntries(Object.entries(d.magi_ip).filter(([, v]) => v)) };
    const links = d.links.filter((l) => l.gateway_id === GW.sel);
    const rows = links.map((l) => `<tr><td><b>${esc(l.name)}</b></td><td class="mono">${esc(l.target_host)}:${l.target_port}</td>
      <td class="mono">puerto ${l.alias_port}</td>
      <td>${l.enabled ? '<span class="st up">ACTIVO</span>' : '<span class="st grace">pendiente</span>'}</td>
      <td class="row"><button class="ghost small" data-gwscript="${l.id}">Script del router</button>
        <button class="small" data-gwtest="${l.id}">Probar y activar</button>
        <button class="danger small" data-gwdel="${l.id}">Quitar</button></td></tr>`).join("");
    box.innerHTML = `
      <p class="muted">Para cuando MAGI está en la <b>misma red</b> que un MikroTik (el «router de acceso») y quiere llegar, a través de él,
        a otros routers que MAGI no ve directamente. El router de acceso reenvía un puerto propio de cada router de abajo hacia su API.</p>
      <ol class="steps">
        <li>Elegí el router de acceso y agregá los routers que están detrás de él.</li>
        <li>Pegá el <b>script del router de acceso</b> y luego el <b>script de cada router de abajo</b>.</li>
        <li>Pulsá <b>Probar y activar</b>: si responde, empieza a monitorearse como cualquier otro.</li>
      </ol>
      <div class="form-grid">
        <div class="field"><label>Router de acceso</label><select id="gw_sel">${d.routers
          .map((r) => `<option value="${r.id}" ${r.id === GW.sel ? "selected" : ""}>${esc(r.name)}${r.host ? " · " + esc(r.host) : ""}</option>`).join("")}</select></div>
        <div class="field"><label>IP de MAGI en esa red</label><input id="gw_magi" value="${esc(GW.magi[GW.sel] || "")}" placeholder="172.24.253.2">
          <small>La IP de este servidor que ve el router de acceso.</small></div>
        <div class="field" style="align-self:end"><button class="ghost" id="gwGatewayScript">Script del router de acceso</button></div>
      </div>
      <h3 style="margin-top:1rem">Routers detrás de este router de acceso</h3>
      ${rows ? `<div class="tablewrap"><table><thead><tr><th>Router</th><th>IP:puerto real</th><th>Reenvío</th><th>Estado</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>`
             : '<p class="muted">Todavía no hay ninguno.</p>'}
      <div class="form-grid" style="margin-top:.6rem">
        <div class="field"><label>Nombre</label><input id="gw_name" placeholder="Torre-Norte" maxlength="60"></div>
        <div class="field"><label>IP privada del router de abajo</label><input id="gw_target" placeholder="172.22.30.2"></div>
        <div class="field"><label>Puerto del API</label><input id="gw_tport" type="number" value="8728" min="1" max="65535"></div>
        <div class="field"><label>IP del router de acceso hacia ese router</label><input id="gw_via" placeholder="172.22.30.1">
          <small>La IP con la que el router de acceso sale hacia el de abajo: es la que el de abajo va a ver como origen.</small></div>
        <div class="field" style="align-self:end"><button id="gwAdd">Agregar router detrás</button></div>
      </div>
      <div id="gwScriptBox"></div>`;
    if (GW.script) gwShowScript();
  } catch (e) {
    box.innerHTML = `<p class="router-err">${esc(e.message)}</p>`;
  }
}

function gwShowScript() {
  const b = $("#gwScriptBox");
  if (!b || !GW.script) return;
  b.innerHTML = `<div class="card" style="background:var(--panel-2);margin-top:.8rem"><b>${esc(GW.script.title)}</b>
    <p class="muted" style="margin:.2rem 0 .5rem">Pegalo completo en una terminal del MikroTik (Winbox → New Terminal). ${GW.script.secret ? "Contiene una contraseña: no lo compartas." : ""}</p>
    <div class="row" style="margin-bottom:.5rem"><button id="gwCopy">Copiar script</button></div>
    <pre class="script">${esc(GW.script.text)}</pre></div>`;
}

document.addEventListener("change", (ev) => {
  if (ev.target.id === "gw_sel") { GW.sel = parseInt(ev.target.value, 10); GW.script = null; renderGateway(); }
  else if (ev.target.id === "gw_magi") GW.magi[GW.sel] = ev.target.value.trim();
});

document.addEventListener("click", async (ev) => {
  const t = ev.target.closest("button");
  if (!t) return;
  try {
    if (t.id === "gwAdd") {
      const body = {
        gateway_id: GW.sel, name: $("#gw_name").value, target_host: $("#gw_target").value,
        target_port: parseInt($("#gw_tport").value, 10) || 8728, via_ip: $("#gw_via").value,
      };
      const r = await api("/api/gateways/links", { method: "POST", body });
      toast(`Agregado: el router de acceso reenviará el puerto ${r.alias_port}`);
      GW.script = { title: `Script del router de abajo «${body.name.trim()}»`, secret: true, text: await api(`/api/gateways/links/${r.id}/script`) };
      await renderGateway();
    } else if (t.id === "gwGatewayScript") {
      const magi = $("#gw_magi").value.trim();
      GW.magi[GW.sel] = magi;
      const sel = $("#gw_sel").selectedOptions[0];
      GW.script = { title: `Script del router de acceso «${sel ? sel.text.split(" · ")[0] : ""}»`, secret: false,
        text: await api(`/api/gateways/${GW.sel}/script?magi_ip=${encodeURIComponent(magi)}`) };
      gwShowScript();
      $("#gwScriptBox").scrollIntoView({ behavior: "smooth", block: "center" });
    } else if (t.dataset.gwscript) {
      GW.script = { title: "Script del router de abajo", secret: true, text: await api(`/api/gateways/links/${t.dataset.gwscript}/script`) };
      gwShowScript();
      $("#gwScriptBox").scrollIntoView({ behavior: "smooth", block: "center" });
    } else if (t.dataset.gwtest) {
      t.disabled = true;
      t.textContent = "Probando…";
      try {
        const r = await api(`/api/gateways/links/${t.dataset.gwtest}/test`, { method: "POST" });
        toast(`Conectó (${r.interfaces} interfaces leídas). Router activado.`);
      } finally {
        renderGateway();
      }
    } else if (t.dataset.gwdel) {
      if (!confirm("¿Quitar este router de MAGI? Se borra su historial. En el MikroTik no se cambia nada.")) return;
      await api(`/api/gateways/links/${t.dataset.gwdel}`, { method: "DELETE" });
      toast("Router quitado");
      GW.script = null;
      renderGateway();
    } else if (t.id === "gwCopy") {
      await navigator.clipboard.writeText(GW.script.text);
      toast("Script copiado");
    }
  } catch (e) {
    toast(e.message, true);
  }
});
