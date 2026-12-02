from mako import config


def test_rejects_things_that_are_not_api_keys(monkeypatch, capsys):
    typed = iter(["MyMacPassword1", "hunter2", ""])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(typed))
    assert config.store_api_key_interactively() is False
    out = capsys.readouterr().out
    assert out.count("doesn't look like an Anthropic API key") == 2
