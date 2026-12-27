from streamlit.testing.v1 import AppTest


def test_review_in_chat(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXCART_PHASE", "1")
    monkeypatch.setenv("DATABASE_URL", str(tmp_path / "ui.sqlite"))
    monkeypatch.setenv("OPENAI_API_KEY", "")
    app = AppTest.from_file("../app.py", default_timeout=20).run()
    assert not app.exception
    app.chat_input[0].set_value("Refund #1001").run()
    assert not app.exception
    assert app.chat_input[0].disabled
    next(b for b in app.button if b.label == "Approve").click().run()
    assert not app.exception
    assert "Completed" in app.text[-1].value
    app.chat_input[0].set_value("Where is it?").run()
    assert "Refunded" in app.text[-1].value


def test_reopen_pending_chat(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXCART_PHASE", "1")
    monkeypatch.setenv("DATABASE_URL", str(tmp_path / "resume.sqlite"))
    monkeypatch.setenv("OPENAI_API_KEY", "")
    app = AppTest.from_file("../app.py", default_timeout=20).run()
    app.chat_input[0].set_value("Cancel #1002").run()
    reopened = AppTest.from_file("../app.py", default_timeout=20).run()
    next(b for b in reopened.button if b.label == "Cancel #1002").click().run()
    next(b for b in reopened.button if b.label == "Decline").click().run()
    assert not reopened.exception
    assert "Declined" in reopened.text[-1].value
