import re
import time

import pytest
from fastapi.testclient import TestClient

from app.gateway import GatewayError, GatewayManager
from test_api import FakeClient
from test_login import login, new_app


def add_router(db, name, host, port=8728):
    return db.execute("INSERT INTO routers(name, host, port, username, password, updated_at) VALUES(?,?,?,?,?,?)",
                      (name, host, port, "u", "p", time.time())).lastrowid


@pytest.fixture
def gw(db):
    return GatewayManager(db)


def test_add_link_creates_a_paused_router_pointing_at_the_gateway_port(db, gw):
    g = add_router(db, "CORE", "172.24.253.1")
    res = gw.add_link(g, "FTTH", "172.22.30.2", 8728, "172.22.30.1", "pw")
    assert res["alias_port"] == 18728
    r = db.one("SELECT * FROM routers WHERE id=?", (res["router_id"],))
    assert (r["host"], r["port"], r["enabled"], r["username"], r["password"]) == ("172.24.253.1", 18728, 0, "mkmonitor", "pw")
    assert gw.add_link(g, "WISP", "172.22.3.2", 8728, "172.22.3.1", "pw2")["alias_port"] == 18729
    assert [l["name"] for l in gw.links()] == ["FTTH", "WISP"] and not any(l["enabled"] for l in gw.links())


def test_add_link_validation(db, gw):
    g = add_router(db, "CORE", "172.24.253.1")
    ok = gw.add_link(g, "FTTH", "172.22.30.2", 8728, "172.22.30.1", "pw")
    for kwargs, text in (
        (dict(name="FTTH"), "Ya existe un router"),
        (dict(name="X", target_host="no-ip"), "no es una IP válida"),
        (dict(name="X", via_ip="999.1.1.1"), "no es una IP válida"),
        (dict(name="X", target_port=0), "puerto"),
        (dict(name="X", target_host="172.24.253.1"), "no puede ser"),
        (dict(name="Y"), "ya está cargado"),
        (dict(name=" "), "nombre"),
        (dict(name="X", gateway_id=999), "no existe"),
        (dict(name="X", gateway_id=ok["router_id"]), "a su vez"),
    ):
        args = dict(gateway_id=g, name="Y", target_host="172.22.30.2", target_port=8728, via_ip="172.22.30.1")
        args.update(kwargs)
        with pytest.raises(GatewayError, match=text):
            gw.add_link(args["gateway_id"], args["name"], args["target_host"], args["target_port"], args["via_ip"], "pw")


def test_gateway_script_has_dnat_snat_and_forward_per_link_and_only_for_magi(db, gw):
    g = add_router(db, "CORE", "172.24.253.1")
    a = gw.add_link(g, "FTTH", "172.22.30.2", 8728, "172.22.30.1", "pw")
    gw.add_link(g, "WISP", "172.22.3.2", 8729, "172.22.3.1", "pw")
    lid = gw.links()[0]["id"]
    text = gw.gateway_script(g, "172.24.253.2")
    assert ":local magi \"172.24.253.2\"" in text
    assert "dst-address=172.24.253.1 dst-port=18728 to-addresses=172.22.30.2 to-ports=8728" in text
    assert "dst-address=172.24.253.1 dst-port=18729 to-addresses=172.22.3.2 to-ports=8729" in text
    assert "action=src-nat protocol=tcp src-address=$magi dst-address=172.22.30.2 dst-port=8728 to-addresses=172.22.30.1" in text
    assert f'comment="MAGI-link-{lid}-fw"' in text and "chain=forward action=accept" in text
    assert text.count("src-address=$magi") >= 9                       # toda regla se limita a la IP de MAGI
    assert text.count("{") == text.count("}") and not re.search(r"\{[a-z_]+\}", text)
    assert "address=$cur" in text and "[:len $cur] > 0" in text         # no pisa ni abre el servicio
    with pytest.raises(GatewayError):
        gw.gateway_script(g, "no-ip")
    other = add_router(db, "SOLO", "10.0.0.9")
    with pytest.raises(GatewayError, match="Todavía no hay"):
        gw.gateway_script(other, "10.0.0.2")
    assert a["alias_port"] == 18728


def test_downstream_script_limits_the_api_user_to_the_gateway_ip(db, gw):
    g = add_router(db, "CORE", "172.24.253.1")
    res = gw.add_link(g, "FTTH", "172.22.30.2", 8728, "172.22.30.1", "s3cr3t-pass")
    lid = gw.links()[0]["id"]
    text = gw.downstream_script(lid)
    assert ':local gw "172.22.30.1"' in text and ':local apiPass "s3cr3t-pass"' in text and ":local apiPort 8728" in text
    assert "group=\"monitor-ro\"" in text and 'address=($gw . "/32")' in text
    assert text.count("{") == text.count("}") and not re.search(r"\{[a-z_]+\}", text)
    assert res["router_id"]


def test_removing_routers_cleans_the_links(db, gw):
    g = add_router(db, "CORE", "172.24.253.1")
    a = gw.add_link(g, "A", "172.22.30.2", 8728, "172.22.30.1", "p")
    gw.add_link(g, "B", "172.22.3.2", 8728, "172.22.3.1", "p")
    gw.forget_router(a["router_id"])
    assert [l["name"] for l in gw.links()] == ["B"]
    gw.forget_router(g)
    assert gw.links() == []


def test_gateway_api_flow_requires_admin_and_activates_on_a_successful_test(tmp_path):
    app = new_app(db_path=str(tmp_path / "m.db"))
    with TestClient(app) as c:
        assert c.get("/api/gateways").status_code == 401
        assert c.post("/api/gateways/links", json={}).status_code == 401
        login(c)
        db = app.state.db
        g = add_router(db, "CORE", "172.24.253.1")
        ov = c.get("/api/gateways").json()
        assert [r["name"] for r in ov["routers"]] == ["CORE"] and ov["links"] == []
        body = {"gateway_id": g, "name": "FTTH", "target_host": "172.22.30.2", "via_ip": "172.22.30.1"}
        assert c.post("/api/gateways/links", json={**body, "target_host": "x"}).status_code == 400
        link = c.post("/api/gateways/links", json=body).json()
        assert link["alias_port"] == 18728
        ov = c.get("/api/gateways").json()
        assert [r["name"] for r in ov["routers"]] == ["CORE"] and ov["links"][0]["enabled"] == 0     # FTTH no es candidato
        assert "dst-port=18728" in c.get("/api/gateways/%d/script?magi_ip=172.24.253.2" % g).text
        assert c.get("/api/gateways/%d/script?magi_ip=x" % g).status_code == 400
        lid = ov["links"][0]["id"]
        assert "apiPass" in c.get(f"/api/gateways/links/{lid}/script").text
        FakeClient.fail = True
        r = c.post(f"/api/gateways/links/{lid}/test")
        assert r.status_code == 502 and "172.24.253.1:18728" in r.json()["detail"]
        assert db.one("SELECT enabled FROM routers WHERE id=?", (link["router_id"],))["enabled"] == 0
        FakeClient.fail = False
        assert c.post(f"/api/gateways/links/{lid}/test").json() == {"ok": True, "interfaces": 1}
        assert db.one("SELECT enabled FROM routers WHERE id=?", (link["router_id"],))["enabled"] == 1
        assert c.get("/gateway.js").status_code == 200
        assert c.delete(f"/api/gateways/links/{lid}").json() == {"ok": True}
        assert db.one("SELECT id FROM routers WHERE id=?", (link["router_id"],)) is None
        assert c.delete(f"/api/gateways/links/{lid}").status_code == 404
        assert c.post("/api/gateways/links/999/test").status_code == 404
