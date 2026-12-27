from unittest.mock import patch

from voxcart.intent import Intent, classify


def test_model_routing_and_fallback(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    with patch("langchain_openai.ChatOpenAI") as model:
        invoke = model.return_value.with_structured_output.return_value.invoke
        invoke.return_value = Intent(action="refund", size="", address="")
        result = classify("Please reimburse me for #1001", "")
        assert (result["action"], result["mode"], result["order_id"]) == (
            "refund",
            "LLM",
            "1001",
        )
        invoke.side_effect = TimeoutError
        result = classify("return #1001", "")
        assert result["action"] == "return"
        assert result["mode"] == "Rules (model unavailable)"
