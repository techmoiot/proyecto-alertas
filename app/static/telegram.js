"use strict";
/* Telegram: token, chat y qué tipos de alerta se avisan. Usa `$`, `esc`, `api`, `toast` de app.js. */

let TG = null;

async function renderTelegram() {
  const box = $("#telegramBox");
  if (!box) return;
  try {
    TG = await api("/api/notify");
  } catch (e) {
    box.innerHTML = `<p class="muted">No se pudo leer la configuración (${esc(e.message)}).</p>`;
    return;
  }
  const c = TG;
  const state = c.active ? '<span class="pill">activo</span>'
    : c.has_token && c.chat ? '<span class="pill warn">apagado</span>' : '<span class="pill warn">sin configurar</span>';
  box.innerHTML = `
    <p>Estado: ${state}${c.from_env ? ' <span class="muted">(token tomado de MKMON_TELEGRAM_TOKEN; si guardas uno aquí, manda este)</span>' : ""}</p>
    <ol class="muted" style="margin:.3rem 0 .8rem 1.1rem">
      <li>En Telegram abre <b>@BotFather</b>, escribe <code>/newbot</code> y copia el token que te da.</li>
      <li>Escríbele cualquier mensaje a tu bot (o añádelo a tu grupo o canal como administrador).</li>
      <li>Para saber el <b>chat</b>: abre <code>https://api.telegram.org/bot&lt;TOKEN&gt;/getUpdates</code> y busca <code>"chat":{"id":…</code>.
          En grupos es un número negativo (-100…).</li>
    </ol>
    <div class="form-grid">
      <div class="field"><label>Token del bot</label>
        <input id="tg_token" type="password" autocomplete="new-password" placeholder="${c.has_token ? "guardado: " + esc(c.token_hint) + " (déjalo vacío para conservarlo)" : "123456:ABC…"}"></div>
      <div class="field"><label>Chat o canal</label><input id="tg_chat" value="${esc(c.chat)}" placeholder="-1001234567890 o @micanal"></div>
      <div class="field"><label>Avisos</label>
        <select id="tg_on"><option value="1" ${c.on ? "selected" : ""}>Activados</option><option value="0" ${c.on ? "" : "selected"}>Pausados</option></select></div>
    </div>
    <h3 style="margin-top:1rem">Qué avisar</h3>
    <div class="checks">${c.catalog.map((k) => `
      <label class="check"><input type="checkbox" data-tgkind="${k.key}" ${c.kinds.includes(k.key) ? "checked" : ""}> ${esc(k.label)}
        ${k.key === "pppoe_down" ? '<small class="muted"> · con muchos clientes puede llenar el chat; la caída masiva ya avisa de los cortes grandes</small>' : ""}</label>`).join("")}
      <label class="check"><input type="checkbox" id="tg_resolved" ${c.resolved ? "checked" : ""}> Avisar también cuando se resuelve (✅)</label>
    </div>
    <div class="row" style="margin-top:.8rem">
      <button id="tgSave">Guardar</button>
      <button class="ghost" id="tgTest">Enviar mensaje de prueba</button>
      ${c.has_token && !c.from_env ? '<button class="ghost danger" id="tgClear">Quitar token</button>' : ""}
    </div>
    <div id="tgResult" style="margin-top:.6rem"></div>`;
}

function tgPayload() {
  const body = {
    chat: $("#tg_chat").value,
    on: $("#tg_on").value === "1",
    resolved: $("#tg_resolved").checked,
    kinds: [...document.querySelectorAll("[data-tgkind]")].filter((x) => x.checked).map((x) => x.dataset.tgkind),
  };
  const tok = $("#tg_token").value.trim();
  if (tok) body.token = tok;
  return body;
}

document.addEventListener("click", async (ev) => {
  const t = ev.target.closest("button");
  if (!t || !["tgSave", "tgTest", "tgClear"].includes(t.id)) return;
  const out = $("#tgResult");
  t.disabled = true;
  try {
    if (t.id === "tgSave") {
      await api("/api/notify", { method: "PUT", body: tgPayload() });
      toast("Telegram guardado");
      await renderTelegram();
    } else if (t.id === "tgTest") {
      await api("/api/notify", { method: "PUT", body: tgPayload() });   // prueba con lo que hay en pantalla
      out.innerHTML = '<span class="muted">Enviando…</span>';
      await api("/api/notify/test", { method: "POST" });
      await renderTelegram();
      $("#tgResult").innerHTML = '<span class="pill">Enviado: revisa el chat de Telegram</span>';
    } else if (t.id === "tgClear") {
      if (!confirm("¿Quitar el token guardado? Dejarás de recibir avisos en Telegram.")) return;
      await api("/api/notify", { method: "PUT", body: { clear_token: true } });
      await renderTelegram();
    }
  } catch (e) {
    toast(e.message, true);
    if (out) out.innerHTML = `<span class="pill crit">${esc(e.message)}</span>`;
  } finally {
    t.disabled = false;
  }
});
