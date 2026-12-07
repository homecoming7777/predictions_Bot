from bot import feed, whatsapp
from tests.test_feed import MATCHES, NOW


class FakeSite:
    def api(self, action, gw=None):
        return {"success": True, "gameweek": 16, "deadline": "2026-12-09 19:30:00"}


class Cfg:
    website_url = "https://predictions.example.com"


def _feed():
    return feed.build_feed(MATCHES, 16, "Africa/Casablanca", now=NOW)


def test_message_has_deadline_matches_and_link():
    text = whatsapp.build_message(_feed(), "2026-12-09 19:30:00", "https://site")
    assert "GW16" in text
    assert "Mercredi 9 décembre à 19:30" in text
    assert "• Arsenal - Chelsea" in text
    assert "• Real Madrid - Man City (Champions League)" in text
    assert "https://site" in text


def test_message_without_deadline_uses_first_kickoff():
    text = whatsapp.build_message(_feed(), None, "")
    assert "Premier match" in text


def test_not_configured(monkeypatch):
    monkeypatch.delenv("GREEN_API_ID_INSTANCE", raising=False)
    result = {}
    whatsapp.announce_new_gameweek(FakeSite(), Cfg(), _feed(), result)
    assert result["whatsapp"]["status"] == "not configured"


def test_sends_to_group(monkeypatch):
    monkeypatch.setenv("GREEN_API_ID_INSTANCE", "1101")
    monkeypatch.setenv("GREEN_API_TOKEN_INSTANCE", "tok")
    monkeypatch.setenv("WHATSAPP_GROUP_ID", "123@g.us")
    sent = {}

    def fake_send(s, chat_id, text, timeout=30):
        sent.update(chat_id=chat_id, text=text, url=whatsapp._endpoint(s, "sendMessage"))
        return {"idMessage": "X"}

    monkeypatch.setattr(whatsapp, "send_text", fake_send)
    result = {}
    whatsapp.announce_new_gameweek(FakeSite(), Cfg(), _feed(), result)
    assert result["whatsapp"]["status"] == "sent"
    assert sent["chat_id"] == "123@g.us"
    assert "19:30" in sent["text"]
    assert sent["url"] == "https://api.green-api.com/waInstance1101/sendMessage/tok"


def test_send_error_never_raises(monkeypatch):
    monkeypatch.setenv("GREEN_API_ID_INSTANCE", "1101")
    monkeypatch.setenv("GREEN_API_TOKEN_INSTANCE", "tok")
    monkeypatch.setenv("WHATSAPP_GROUP_ID", "123@g.us")

    def boom(*a, **k):
        raise RuntimeError("down")

    monkeypatch.setattr(whatsapp, "send_text", boom)
    result = {}
    whatsapp.announce_new_gameweek(FakeSite(), Cfg(), _feed(), result)
    assert result["whatsapp"]["status"] == "error"
