from streamlit.testing.v1 import AppTest


def test_preview_navigation(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", str(tmp_path / "demo.sqlite"))
    monkeypatch.setenv("VOXCART_PHASE", "2")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setenv("EMBEDDING_MODEL", "local")
    app = AppTest.from_file("../app.py", default_timeout=20).run()
    next(b for b in app.button if b.label == "Explore Phase 3 approvals").click().run()
    assert app.title[0].value == "Refund approval"
    for key, phrase in [
        ("APPROVED", "Simulated refund"),
        ("REJECTED", "Staff declined"),
        ("MODIFIED", "Terms updated"),
        ("MORE_INFORMATION_REQUIRED", "tracking reference"),
    ]:
        app.segmented_control[0].set_value(key).run()
        assert not app.exception and any(phrase in item.value for item in app.text)
    app.button[0].click().run()
    assert app.chat_input and not app.exception


def test_read_only_preview(tmp_path, monkeypatch):
    database = tmp_path / "private.sqlite"
    monkeypatch.setenv("VOXCART_PHASE", "3")
    monkeypatch.setenv("DATABASE_URL", str(database))
    app = AppTest.from_file("../app.py", default_timeout=20)
    app.query_params["preview"] = "phase3"
    app.run()
    assert app.title[0].value == "Refund approval" and not database.exists()
    assert [b.label for b in app.button] == ["Back to VoxCart"]
