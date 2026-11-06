"""Notificaciones por Telegram, configurables desde la web (no bloquean el motor de alertas).

Qué se avisa se elige por tipo de alerta. El token y el chat se guardan en la base (tabla settings); si no hay
nada guardado se usan las variables de entorno MKMON_TELEGRAM_TOKEN / MKMON_TELEGRAM_CHAT.
"""

import json
import logging
import queue
import re
import threading
import urllib.error
import urllib.request

log = logging.getLogger("mkmonitor.notify")

# (clave, nombre en pantalla, tipos de alerta del motor que cubre, se avisa por defecto)
KINDS: list[tuple[str, str, tuple[str, ...], bool]] = [
    ("router_down", "Router sin respuesta", ("router_down",), True),
    ("pppoe_mass", "Caída masiva de PPPoE", ("pppoe_mass",), True),
    ("pon_down", "Sector / PON caído (OLT)", ("pon_down",), True),
    ("link_down", "Enlace caído", ("link_down",), True),
    ("threshold", "Tope de tráfico superado", ("threshold_rx", "threshold_tx"), True),
    ("anomaly", "Tráfico anormal en una interfaz", ("anomaly_rx", "anomaly_tx"), True),
    # Con ~1500 clientes un corte genera cientos de avisos sueltos: por eso apagado de fábrica.
    ("pppoe_down", "Cliente PPPoE desconectado (uno por uno)", ("pppoe_down",), False),
]
_GROUP_OF = {kind: key for key, _label, kinds, _d in KINDS for kind in kinds}
_DEFAULT_ON = [key for key, _l, _k, default in KINDS if default]

TOKEN_RE = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{20,}$")
CHAT_RE = re.compile(r"^(-?\d{3,}|@[A-Za-z][A-Za-z0-9_]{4,})$")


class NotifyError(ValueError):
    pass


class Notifier:
    def __init__(self, db=None, token: str = "", chat_id: str = ""):
        self.db = db
        self._env_token = token.strip()
        self._env_chat = chat_id.strip()
        self._queue: queue.Queue[str] = queue.Queue(maxsize=200)
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    # ----------------------------------------------------------------- configuración

    def _get(self, key: str) -> str | None:
        if self.db is None:
            return None
        row = self.db.one("SELECT value FROM settings WHERE key=?", (key,))
        return row["value"] if row else None

    def _put(self, key: str, value: str) -> None:
        self.db.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    def config(self) -> dict:
        token = self._get("tg_token")
        chat = self._get("tg_chat")
        kinds = self._get("tg_kinds")
        resolved = self._get("tg_resolved")
        on = self._get("tg_on")
        return {
            "token": (token if token is not None else self._env_token),
            "chat": (chat if chat is not None else self._env_chat),
            "kinds": ([k for k in kinds.split(",") if k in {g[0] for g in KINDS}] if kinds is not None
                      else list(_DEFAULT_ON)),
            "resolved": (resolved != "0"),
            "on": (on != "0"),
        }

    def public_config(self) -> dict:
        """Lo que ve el panel: nunca el token completo."""
        c = self.config()
        tok = c["token"]
        return {
            "has_token": bool(tok),
            "token_hint": (tok.split(":")[0] + ":…" + tok[-4:]) if tok else "",
            "chat": c["chat"],
            "on": c["on"],
            "resolved": c["resolved"],
            "kinds": c["kinds"],
            "catalog": [{"key": k, "label": label, "default": d} for k, label, _kinds, d in KINDS],
            "active": self.enabled,
            "from_env": self._get("tg_token") is None and bool(self._env_token),
        }

    def save(self, token: str | None = None, chat: str | None = None, kinds: list[str] | None = None,
             resolved: bool | None = None, on: bool | None = None, clear_token: bool = False) -> None:
        if self.db is None:
            raise NotifyError("Sin base de datos")
        if token is not None and token.strip():
            if not TOKEN_RE.match(token.strip()):
                raise NotifyError("El token no tiene el formato de BotFather (123456:ABC…)")
            self._put("tg_token", token.strip())
        if clear_token:
            self._put("tg_token", "")
        if chat is not None:
            chat = chat.strip()
            if chat and not CHAT_RE.match(chat):
                raise NotifyError("El chat debe ser un número (por ejemplo -1001234567890) o @canal")
            self._put("tg_chat", chat)
        if kinds is not None:
            valid = {g[0] for g in KINDS}
            bad = [k for k in kinds if k not in valid]
            if bad:
                raise NotifyError(f"Tipo de alerta desconocido: {bad[0]}")
            self._put("tg_kinds", ",".join(dict.fromkeys(kinds)))
        if resolved is not None:
            self._put("tg_resolved", "1" if resolved else "0")
        if on is not None:
            self._put("tg_on", "1" if on else "0")

    @property
    def enabled(self) -> bool:
        c = self.config()
        return bool(c["on"] and c["token"] and c["chat"])

    def wants(self, kind: str | None, resolved: bool = False) -> bool:
        c = self.config()
        if not (c["on"] and c["token"] and c["chat"]):
            return False
        if resolved and not c["resolved"]:
            return False
        if kind is None:
            return True
        group = _GROUP_OF.get(kind)
        return group in c["kinds"] if group else True       # un tipo nuevo no se silencia por accidente

    # ------------------------------------------------------------------------ envío

    def send(self, text: str, kind: str | None = None, resolved: bool = False) -> None:
        if not self.wants(kind, resolved):
            return
        self._ensure_thread()
        try:
            self._queue.put_nowait(text)
        except queue.Full:
            log.warning("Cola de notificaciones llena; se descarta un mensaje")

    def test(self) -> None:
        """Envía un mensaje de prueba ya mismo; lanza NotifyError con el motivo si falla."""
        c = self.config()
        if not c["token"] or not c["chat"]:
            raise NotifyError("Falta el token o el chat")
        try:
            self._post("✅ MAGI: prueba de Telegram. Si lees esto, las alertas llegarán a este chat.",
                       c["token"], c["chat"])
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = json.loads(exc.read().decode()).get("description", "")
            except Exception:  # noqa: BLE001
                pass
            raise NotifyError(f"Telegram respondió {exc.code}: {detail or exc.reason}") from None
        except Exception as exc:  # noqa: BLE001
            raise NotifyError(f"No se pudo llegar a Telegram ({type(exc).__name__}). "
                              f"Revisa que el servidor tenga salida a internet.") from None

    def _ensure_thread(self) -> None:
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="notifier", daemon=True)
                self._thread.start()

    def _run(self) -> None:
        while True:
            text = self._queue.get()
            try:
                c = self.config()
                if c["token"] and c["chat"]:
                    self._post(text, c["token"], c["chat"])
            except Exception as exc:  # noqa: BLE001
                # No se escribe el error crudo: la URL de la API lleva el token.
                log.warning("No se pudo enviar a Telegram (%s)", type(exc).__name__)

    @staticmethod
    def _post(text: str, token: str, chat: str) -> None:
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        body = json.dumps({"chat_id": chat, "text": text[:4000]}).encode()
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310
            resp.read()
