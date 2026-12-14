import json
import os
from pathlib import Path

from fastapi.testclient import TestClient

from buwubot.app import create_app
from buwubot.site_config import (
    load_local_env,
    load_site_config,
    owner_relation_tag_set,
    resolve_data_dir,
)


def test_site_config_falls_back_to_mock_without_local_data_dir(tmp_path, monkeypatch):
    monkeypatch.delenv("LOCAL_DATA_DIR", raising=False)
    cfg = load_site_config(tmp_path)
    assert cfg["site_title"] == "BuwuBot"
    assert cfg["brand_name"] == "BuwuBot"
    assert cfg["app_title"] == "BuwuBot"
    assert owner_relation_tag_set(cfg) == {"与管理者相处"}

    with TestClient(create_app(tmp_path, run_bot=False), base_url="http://127.0.0.1") as client:
        res = client.get("/api/site-config")
        assert res.status_code == 200
        assert res.json() == {
            "site_title": "BuwuBot",
            "brand_name": "BuwuBot",
            "footer_note": "",
        }


def test_site_config_and_data_dir_load_from_local_data_dir(tmp_path, monkeypatch):
    local_dir = tmp_path / "local"
    (local_dir / "data").mkdir(parents=True)
    (local_dir / "site-config.json").write_text(
        json.dumps(
            {
                "site_title": "CustomBot",
                "brand_name": "CustomBrand",
                "app_title": "CustomApp",
                "footer_note": "Local",
                "owner_relation_tags": ["自定义关系"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (local_dir / ".env").write_text("TEST_LOCAL_ENV_VAR=hello-local\n", encoding="utf-8")

    monkeypatch.setenv("LOCAL_DATA_DIR", str(local_dir))
    monkeypatch.delenv("TEST_LOCAL_ENV_VAR", raising=False)

    assert resolve_data_dir() == (local_dir / "data").resolve()
    load_local_env()
    assert os.environ.get("TEST_LOCAL_ENV_VAR") == "hello-local"

    cfg = load_site_config()
    assert cfg["site_title"] == "CustomBot"
    assert cfg["brand_name"] == "CustomBrand"
    assert "自定义关系" in owner_relation_tag_set(cfg)

    with TestClient(create_app(run_bot=False), base_url="http://127.0.0.1") as client:
        res = client.get("/api/site-config")
        assert res.status_code == 200
        payload = res.json()
        assert payload["site_title"] == "CustomBot"
        assert payload["brand_name"] == "CustomBrand"
        assert "owner_relation_tags" not in payload
        assert Path(client.app.state.store.path).parent == (local_dir / "data").resolve()
