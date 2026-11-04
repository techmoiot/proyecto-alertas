"""Conexión directa por LAN con redirección: MAGI llega a un MikroTik «de acceso» y, a través de él, a otros
routers que MAGI no ve directamente.

El router de acceso reenvía un puerto propio de cada router de abajo hacia su API (dst-nat), y cambia el origen
(src-nat) para que la respuesta vuelva por él. En MAGI, cada router de abajo se carga con la IP del router de
acceso y ese puerto. Este módulo solo reparte puertos y genera los scripts; no toca ningún router por sí mismo.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import time

ALIAS_PORT_START = 18728
USER = "mkmonitor"

GATEWAY_HEAD = """\
# ============================================================================
#  MAGI - router de ACCESO (RouterOS 7)
#  Pegá TODO este bloque (desde "{{" hasta "}}") en una terminal de «{name}».
#
#  Qué hace:
#   1. Permite el API para la IP de MAGI ({magi}) SIN quitar las direcciones que ya tenía el servicio.
#   2. Por cada router de abajo, reenvía un puerto de este router hacia su API (dst-nat) y cambia el
#      origen (src-nat) para que la respuesta vuelva por acá. Solo para la IP de MAGI.
#   3. Acepta ese tráfico en el firewall (cadena forward), solo desde MAGI y solo hacia ese puerto.
#  Se puede volver a pegar: actualiza lo que ya existe (reglas con comentario «MAGI-link-N»).
# ============================================================================
{{
:local magi "{magi}"

# 1) API permitido desde MAGI (sin pisar lo existente; si estaba abierto a todos, se deja igual)
:local cur [/ip service get api address]
:if (([:len $cur] > 0) && ([:len [:find $cur ($magi . "/32")]] = 0)) do={{
  :set cur ($cur, ($magi . "/32"))
  /ip service set api disabled=no address=$cur
}}
"""

GATEWAY_LINK = """
# --- {name}: {gw_host}:{alias} -> {target}:{tport}
:do {{
  :if ([:len [/ip firewall nat find comment="MAGI-link-{id}"]] = 0) do={{
    :do {{
      /ip firewall nat add chain=dstnat action=dst-nat protocol=tcp src-address=$magi dst-address={gw_host} dst-port={alias} to-addresses={target} to-ports={tport} comment="MAGI-link-{id}" place-before=0
    }} on-error={{
      /ip firewall nat add chain=dstnat action=dst-nat protocol=tcp src-address=$magi dst-address={gw_host} dst-port={alias} to-addresses={target} to-ports={tport} comment="MAGI-link-{id}"
    }}
  }} else={{
    /ip firewall nat set [find comment="MAGI-link-{id}"] src-address=$magi dst-address={gw_host} dst-port={alias} to-addresses={target} to-ports={tport}
  }}
  :if ([:len [/ip firewall nat find comment="MAGI-link-{id}-src"]] = 0) do={{
    :do {{
      /ip firewall nat add chain=srcnat action=src-nat protocol=tcp src-address=$magi dst-address={target} dst-port={tport} to-addresses={via} comment="MAGI-link-{id}-src" place-before=0
    }} on-error={{
      /ip firewall nat add chain=srcnat action=src-nat protocol=tcp src-address=$magi dst-address={target} dst-port={tport} to-addresses={via} comment="MAGI-link-{id}-src"
    }}
  }} else={{
    /ip firewall nat set [find comment="MAGI-link-{id}-src"] src-address=$magi dst-address={target} dst-port={tport} to-addresses={via}
  }}
  :if ([:len [/ip firewall filter find comment="MAGI-link-{id}-fw"]] = 0) do={{
    :do {{
      /ip firewall filter add chain=forward action=accept protocol=tcp src-address=$magi dst-address={target} dst-port={tport} comment="MAGI-link-{id}-fw" place-before=0
    }} on-error={{
      /ip firewall filter add chain=forward action=accept protocol=tcp src-address=$magi dst-address={target} dst-port={tport} comment="MAGI-link-{id}-fw"
    }}
  }}
}} on-error={{ :put "MAGI: falló la configuración de {name}" }}
"""

GATEWAY_TAIL = """
:put "MAGI: router de acceso configurado ({count} router(s) detrás). Ahora pegá el script de cada router de abajo."
}}
"""

DOWNSTREAM = """\
# ============================================================================
#  MAGI - router DETRÁS de «{gw}» (RouterOS 7)
#  Pegá TODO este bloque (desde "{{" hasta "}}") en una terminal de «{name}».
#
#  Qué hace:
#   1. Crea el usuario de SOLO lectura «{user}» (grupo monitor-ro) limitado a {via}.
#   2. Permite el API para {via} sin quitar las direcciones que ya tenía el servicio.
#   3. Acepta en el firewall (input) el API solo desde {via}.
#  {via} es la IP con la que el router de acceso llega a este router.
#  Este script contiene la contraseña del usuario: no lo compartas ni lo guardes en chats.
# ============================================================================
{{
:local gw "{via}"
:local apiUser "{user}"
:local apiPass "{password}"
:local apiPort {tport}

:if ([:len [/user group find name="monitor-ro"]] = 0) do={{
  /user group add name="monitor-ro" policy=read,api,ssh comment="MAGI: solo lectura"
}}
:if ([:len [/user find name=$apiUser]] = 0) do={{
  /user add name=$apiUser group="monitor-ro" password=$apiPass comment="MAGI"
}} else={{
  /user set [find name=$apiUser] group="monitor-ro" password=$apiPass
}}
/user set [find name=$apiUser] address=($gw . "/32")

:local cur [/ip service get api address]
:if (([:len $cur] > 0) && ([:len [:find $cur ($gw . "/32")]] = 0)) do={{
  :set cur ($cur, ($gw . "/32"))
}}
/ip service set api disabled=no port=$apiPort address=$cur

:if ([:len [/ip firewall filter find comment="MAGI api (acceso)"]] = 0) do={{
  :do {{
    /ip firewall filter add chain=input action=accept protocol=tcp src-address=($gw . "/32") dst-port=$apiPort comment="MAGI api (acceso)" place-before=0
  }} on-error={{
    /ip firewall filter add chain=input action=accept protocol=tcp src-address=($gw . "/32") dst-port=$apiPort comment="MAGI api (acceso)"
  }}
}}

:put "MAGI: {name} listo. En MAGI pulsá «Probar y activar»."
}}
"""


class GatewayError(Exception):
    """Dato inválido o conflicto (el mensaje se muestra al usuario)."""


def ipv4(value: str, label: str) -> str:
    try:
        return str(ipaddress.IPv4Address((value or "").strip()))
    except ValueError:
        raise GatewayError(f"{label}: «{value}» no es una IP válida (ej.: 172.22.30.2)") from None


def local_ip_towards(host: str) -> str:
    """IP que este servidor usaría para llegar a `host` (no envía ningún paquete)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((host, 9))
            return s.getsockname()[0]
    except OSError:
        return ""


def clean(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9 ._-]", "_", text)


class GatewayManager:
    def __init__(self, db, clock=time.time):
        self.db = db
        self.clock = clock

    # ------------------------------------------------------------------ consulta

    def links(self) -> list[dict]:
        return self.db.query(
            "SELECT l.id, l.gateway_id, g.name AS gateway, l.router_id, l.name, l.target_host, l.target_port, "
            "l.via_ip, l.alias_port, COALESCE(r.enabled, 0) AS enabled FROM gw_links l "
            "LEFT JOIN routers g ON g.id = l.gateway_id LEFT JOIN routers r ON r.id = l.router_id ORDER BY l.id")

    def link(self, link_id: int) -> dict | None:
        return self.db.one("SELECT * FROM gw_links WHERE id=?", (link_id,))

    def overview(self) -> dict:
        routers = self.db.query("SELECT id, name, host, port FROM routers ORDER BY name")
        linked = {r["router_id"] for r in self.db.query("SELECT router_id FROM gw_links")}
        candidates = [r for r in routers if r["id"] not in linked]
        return {"routers": candidates, "links": self.links(),
                "magi_ip": {str(r["id"]): local_ip_towards(r["host"]) for r in candidates}}

    # ------------------------------------------------------------------ alta / baja

    def _alias_port(self) -> int:
        used = {r["alias_port"] for r in self.db.query("SELECT alias_port FROM gw_links")}
        used |= {r["port"] for r in self.db.query("SELECT port FROM routers")}
        port = ALIAS_PORT_START
        while port in used:
            port += 1
        return port

    def add_link(self, gateway_id: int, name: str, target_host: str, target_port: int, via_ip: str,
                 password: str) -> dict:
        name = name.strip()
        if not name:
            raise GatewayError("Poné un nombre para el router")
        if self.db.one("SELECT id FROM routers WHERE lower(name)=lower(?)", (name,)):
            raise GatewayError(f"Ya existe un router llamado «{name}»")
        gw = self.db.one("SELECT id, name, host FROM routers WHERE id=?", (gateway_id,))
        if not gw:
            raise GatewayError("El router de acceso no existe")
        if self.link_by_router(gateway_id):
            raise GatewayError("Ese router de acceso es a su vez un router de abajo de otro: elegí uno al que MAGI llegue directo")
        target = ipv4(target_host, "IP del router de abajo")
        via = ipv4(via_ip, "IP del router de acceso hacia ese router")
        if not 1 <= int(target_port) <= 65535:
            raise GatewayError("El puerto del API debe estar entre 1 y 65535")
        if target == gw["host"]:
            raise GatewayError("La IP del router de abajo no puede ser la del router de acceso")
        dup = self.db.one("SELECT id FROM gw_links WHERE gateway_id=? AND target_host=? AND target_port=?",
                          (gateway_id, target, int(target_port)))
        if dup:
            raise GatewayError("Ese router ya está cargado detrás de este router de acceso")
        alias = self._alias_port()
        now = self.clock()
        # Queda pausado hasta que se pegue el script y se pulse «Probar y activar» (sin alertas de «sin respuesta»).
        rid = self.db.execute(
            "INSERT INTO routers(name, host, port, username, password, use_ssl, enabled, updated_at) "
            "VALUES(?,?,?,?,?,0,0,?)", (name, gw["host"], alias, USER, password, now)).lastrowid
        lid = self.db.execute(
            "INSERT INTO gw_links(gateway_id, router_id, name, target_host, target_port, via_ip, alias_port, created_at) "
            "VALUES(?,?,?,?,?,?,?,?)", (gateway_id, rid, name, target, int(target_port), via, alias, now)).lastrowid
        return {"id": lid, "router_id": rid, "alias_port": alias}

    def link_by_router(self, router_id: int) -> dict | None:
        return self.db.one("SELECT * FROM gw_links WHERE router_id=?", (router_id,))

    def remove_link(self, link_id: int) -> int | None:
        """Quita el vínculo; devuelve el id del router de abajo (para que quien llama lo elimine)."""
        row = self.link(link_id)
        if not row:
            return None
        self.db.execute("DELETE FROM gw_links WHERE id=?", (link_id,))
        return row["router_id"]

    def forget_router(self, router_id: int) -> None:
        """Si se borra un router: sus vínculos como router de abajo, y como router de acceso, se quitan."""
        self.db.execute("DELETE FROM gw_links WHERE router_id=? OR gateway_id=?", (router_id, router_id))

    # ------------------------------------------------------------------ scripts

    def gateway_script(self, gateway_id: int, magi_ip: str) -> str:
        gw = self.db.one("SELECT id, name, host FROM routers WHERE id=?", (gateway_id,))
        if not gw:
            raise GatewayError("El router de acceso no existe")
        magi = ipv4(magi_ip, "IP de MAGI")
        links = self.db.query("SELECT * FROM gw_links WHERE gateway_id=? ORDER BY id", (gateway_id,))
        if not links:
            raise GatewayError("Todavía no hay routers cargados detrás de este router de acceso")
        out = GATEWAY_HEAD.format(name=clean(gw["name"]), magi=magi)
        for l in links:
            out += GATEWAY_LINK.format(id=l["id"], name=clean(l["name"]), gw_host=gw["host"], alias=l["alias_port"],
                                       target=l["target_host"], tport=l["target_port"], via=l["via_ip"])
        return out + GATEWAY_TAIL.format(count=len(links))

    def downstream_script(self, link_id: int) -> str:
        l = self.link(link_id)
        if not l:
            raise GatewayError("Vínculo no encontrado")
        gw = self.db.one("SELECT name FROM routers WHERE id=?", (l["gateway_id"],))
        r = self.db.one("SELECT username, password FROM routers WHERE id=?", (l["router_id"],))
        return DOWNSTREAM.format(gw=clean(gw["name"] if gw else "?"), name=clean(l["name"]), user=r["username"],
                                 password=r["password"], via=l["via_ip"], tport=l["target_port"])
