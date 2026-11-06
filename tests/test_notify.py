import urllib.error

import pytest

from app.db import DB
from app.notify import Notifier, NotifyError

TOKEN = "123456789:AAAbbbCCCdddEEEfffGGGhhhIII_jjj"


@pytest.fixture
def nt(monkeypatch):
    n = Notifier(DB(":memory:"))
    sent = []
    monkeypatch.setattr(Notifier, "_post", staticmethod(lambda text, token, chat: sent.append((text, token, chat))))
    n.sent = sent
    return n


def drain(n):
    n.send("x")                      # asegura el hilo
    import time
    time.sleep(0.2)


def test_disabled_until_token_and_chat(nt):
    assert not nt.enabled
    nt.save(token=TOKEN)
    assert not nt.enabled
    nt.save(chat="-1001234567890")
    assert nt.enabled


def test_env_values_are_the_fallback_and_db_wins():
    db = DB(":memory:")
    n = Notifier(db, "999999:ENVtokenENVtokenENVtokenENV", "-100999")
    assert n.enabled and n.config()["chat"] == "-100999"
    n.save(chat="@micanal")
    assert n.config()["chat"] == "@micanal"
    assert n.public_config()["from_env"] is True        # el token sigue viniendo del entorno


def test_defaults_alert_kinds_and_pppoe_individual_off(nt):
    nt.save(token=TOKEN, chat="-1001234567890")
    assert nt.wants("router_down") and nt.wants("pppoe_mass") and nt.wants("pon_down")
    assert nt.wants("threshold_rx") and nt.wants("anomaly_tx") and nt.wants("link_down")
    assert not nt.wants("pppoe_down")                   # un corte grande genera cientos: apagado de fábrica
    assert nt.wants("tipo_nuevo")                       # un tipo desconocido no se silencia por accidente


def test_choose_which_kinds_and_resolved(nt):
    nt.save(token=TOKEN, chat="-1001234567890", kinds=["pppoe_mass"], resolved=False)
    assert nt.wants("pppoe_mass") and not nt.wants("router_down")
    assert not nt.wants("pppoe_mass", resolved=True)    # sin avisos de «resuelto»
    nt.save(resolved=True)
    assert nt.wants("pppoe_mass", resolved=True)
    nt.save(on=False)
    assert not nt.enabled and not nt.wants("pppoe_mass")


def test_send_respects_filter(nt):
    nt.save(token=TOKEN, chat="-1001234567890", kinds=["router_down"])
    nt.send("caída masiva", "pppoe_mass")
    nt.send("router caído", "router_down")
    import time
    time.sleep(0.3)
    assert [m[0] for m in nt.sent] == ["router caído"]


def test_validation_and_token_is_never_exposed(nt):
    with pytest.raises(NotifyError):
        nt.save(token="no-es-un-token")
    with pytest.raises(NotifyError):
        nt.save(chat="hola que tal")
    with pytest.raises(NotifyError):
        nt.save(kinds=["inventado"])
    nt.save(token=TOKEN, chat="-100123")
    pub = nt.public_config()
    assert TOKEN not in str(pub) and pub["token_hint"].endswith(TOKEN[-4:])
    nt.save(token="")                                   # vacío = conservar
    assert nt.config()["token"] == TOKEN
    nt.save(clear_token=True)
    assert not nt.enabled and not nt.public_config()["has_token"]


def test_test_reports_telegram_error_without_leaking_token(monkeypatch):
    n = Notifier(DB(":memory:"))
    n.save(token=TOKEN, chat="-100123")

    def boom(text, token, chat):
        raise urllib.error.URLError(f"https://api.telegram.org/bot{token}/sendMessage")
    monkeypatch.setattr(Notifier, "_post", staticmethod(boom))
    with pytest.raises(NotifyError) as e:
        n.test()
    assert TOKEN not in str(e.value)
