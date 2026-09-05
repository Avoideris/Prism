"""cc-switch 导入的解析语义与路径闸门锁定（§3.1）。

这批用例的取材全是**真机 cc-switch 库里实际存在的形态**，不是想象出来的：
  - claude 条目的 `settings_config.env` 里 `ANTHROPIC_MODEL` 有时压根不存在
    （真机上那条名叫"百倍"的中转就只有 BASE_URL + AUTH_TOKEN）；
  - 同一批中转里既有 `https://x.com` 也有 `https://x.com/v1` 两种地址写法；
  - openclaw 条目是结构化的 `{baseUrl, apiKey, api, models[]}`；
  - codex 条目是 TOML + `wire_api="responses"`，Prism 没有这条调用分支。

锁定重点有两处**会静默出错**的地方：地址尾部 `/v1` 不剥会拼成 `/v1/v1/messages`
（远端 404，但在 UI 上只显示「模型调用失败」）；以及 Key 一旦从预览接口漏出去，
泄漏是不可逆的，所以掩码函数单独钉死。
"""
from __future__ import annotations

import json
import sqlite3

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1.ai import (
    CCSwitchImportIn,
    _ccswitch_path,
    _ccswitch_proxy_view,
    _read_ccswitch_db,
    import_llm_configs_from_ccswitch,
)
from app.core.exceptions import BadRequestError
from app.database import Base
from app.models.ai import LLMConfig
from app.services.ccswitch_import import (
    SUPPORTED_APP_TYPES,
    TARGET_PROVIDER,
    mask_key,
    normalize_base_url,
    parse_legacy_json,
    parse_provider_row,
    parse_rows,
)
from app.services.llm_presets import PRESETS_BY_VALUE, protocol_of, resolve_base_url


def _claude_row(name="官方中转", base="https://relay.example.com", model="claude-opus-5", **kw):
    env = {"ANTHROPIC_BASE_URL": base, "ANTHROPIC_AUTH_TOKEN": "sk-relay-abcdef123456"}
    if model:
        env["ANTHROPIC_MODEL"] = model
    row = {
        "id": kw.pop("id", "p-1"),
        "app_type": "claude",
        "name": name,
        "settings_config": json.dumps({"env": env}),
        "meta": json.dumps({"apiFormat": "anthropic"}),
        "in_failover_queue": 0,
        "sort_index": None,
    }
    row.update(kw)
    return row


def _openclaw_row(name="openclaw 网关", **kw):
    row = {
        "id": kw.pop("id", "o-1"),
        "app_type": "openclaw",
        "name": name,
        "settings_config": json.dumps(
            {
                "baseUrl": "https://ocw.example.com",
                "apiKey": "sk-ocw-zzzzzz999999",
                "api": "anthropic-messages",
                "models": [{"id": "claude-sonnet-5"}, {"id": "claude-haiku-4-5"}],
            }
        ),
        "meta": json.dumps({"customUserAgent": "claude-cli/1.0.60"}),
        "in_failover_queue": 1,
        "sort_index": 0,
    }
    row.update(kw)
    return row


# ---------- 字段映射 ----------
def test_claude_env_shape_maps_to_prism_fields():
    item = parse_provider_row(_claude_row())
    assert item["importable"] and item["reason"] == ""
    assert item["provider"] == TARGET_PROVIDER
    assert item["base_url"] == "https://relay.example.com"
    assert item["model"] == "claude-opus-5"
    assert item["api_key"] == "sk-relay-abcdef123456"
    assert item["ref"] == "p-1@claude"


def test_model_falls_back_through_the_tier_defaults():
    """没有 ANTHROPIC_MODEL 时按档位默认模型逐级取——真机上很多条目只设了 OPUS。"""
    row = _claude_row(model=None)
    env = json.loads(row["settings_config"])["env"]
    env["ANTHROPIC_DEFAULT_OPUS_MODEL"] = "claude-opus-5"
    env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] = "claude-haiku-4-5"
    row["settings_config"] = json.dumps({"env": env})

    item = parse_provider_row(row)
    assert item["model"] == "claude-opus-5", "应优先取 OPUS 档，而不是随字典顺序"
    assert item["importable"]


def test_openclaw_structured_shape_and_custom_user_agent():
    item = parse_provider_row(_openclaw_row())
    assert item["importable"]
    assert item["base_url"] == "https://ocw.example.com"
    assert item["model"] == "claude-sonnet-5", "取 models[0].id"
    assert item["user_agent"] == "claude-cli/1.0.60"


def test_openclaw_non_anthropic_api_is_blocked_with_reason():
    row = _openclaw_row()
    cfg = json.loads(row["settings_config"])
    cfg["api"] = "openai-chat"
    row["settings_config"] = json.dumps(cfg)

    item = parse_provider_row(row)
    assert not item["importable"]
    assert "openai-chat" in item["reason"]


# ---------- 地址归一（这条不成立就会 404 且看不出原因） ----------
@pytest.mark.parametrize(
    "given,expected",
    [
        ("https://x.example.com/v1", "https://x.example.com"),
        ("https://x.example.com/v1/", "https://x.example.com"),
        ("https://x.example.com/V1", "https://x.example.com"),
        ("https://x.example.com/", "https://x.example.com"),
        ("https://x.example.com/api/v1", "https://x.example.com/api"),
    ],
)
def test_anthropic_base_url_strips_trailing_v1(given, expected):
    assert normalize_base_url(given, "anthropic") == expected


def test_openai_base_url_keeps_its_v1():
    """OpenAI 侧刻意不对称：那边拼的是 `{base}/chat/completions`，剥掉 /v1 就打不通。"""
    assert normalize_base_url("https://api.deepseek.com/v1", "openai") == "https://api.deepseek.com/v1"


def test_runtime_resolve_also_strips_v1_for_anthropic():
    """入库前归一之外，运行期也要兜一次——手填的地址不经过解析层。

    没有这一层时，`{base}/v1/messages` 会拼成 `.../v1/v1/messages`，远端 404，
    而 `_call_llm` 把它包成「模型调用失败】HTTPStatusError」——读起来像上游挂了。
    """
    cfg = LLMConfig(
        name="手填的中转", provider=TARGET_PROVIDER, model="claude-opus-5",
        api_key="k", base_url="https://relay.example.com/v1",
    )
    assert protocol_of(cfg) == "anthropic"
    assert resolve_base_url(cfg, "https://api.anthropic.com") == "https://relay.example.com"

    openai_cfg = LLMConfig(
        name="兼容网关", provider="deepseek", model="deepseek-chat",
        api_key="k", base_url="https://api.deepseek.com/v1",
    )
    assert resolve_base_url(openai_cfg, "") == "https://api.deepseek.com/v1"


def test_claude_compatible_preset_has_no_official_fallback_url():
    """中转预设的兜底地址必须为空：否则漏填地址会拿中转的 Key 打到 Anthropic 官方去。"""
    assert PRESETS_BY_VALUE[TARGET_PROVIDER]["base_url"] == ""
    assert PRESETS_BY_VALUE[TARGET_PROVIDER]["protocol"] == "anthropic"
    assert PRESETS_BY_VALUE["ccswitch_proxy"]["requires_key"] is False


# ---------- 缺字段 / 不支持的 app_type ----------
def test_entry_without_model_is_not_importable():
    """真机上"百倍"那条只有 BASE_URL + AUTH_TOKEN，导进去必然调不通，宁可挡住。"""
    item = parse_provider_row(_claude_row(name="百倍", model=None))
    assert not item["importable"]
    assert "模型名" in item["reason"]
    assert item["base_url"] and item["api_key"], "字段仍要解析出来，好让用户知道差的是哪一项"


def test_entry_without_key_is_not_importable():
    row = _claude_row()
    row["settings_config"] = json.dumps({"env": {"ANTHROPIC_BASE_URL": "https://a.example.com"}})
    item = parse_provider_row(row)
    assert not item["importable"]
    assert "API Key" in item["reason"] and "模型名" in item["reason"]


@pytest.mark.parametrize(
    "app_type,keyword",
    [
        ("codex", "responses"),
        ("gemini", "Gemini"),
        ("claude-desktop", "重复"),
        ("grokbuild", "app_type"),
    ],
)
def test_unsupported_app_types_are_listed_with_a_reason(app_type, keyword):
    """不支持的一律**列出来写原因**：静默丢会让"导入 9 条"读起来像"全都导了"。"""
    item = parse_provider_row({"id": "x", "app_type": app_type, "name": "某条", "settings_config": "{}"})
    assert not item["importable"]
    assert keyword in item["reason"]


def test_malformed_settings_config_does_not_raise():
    """settings_config 存了半截 JSON 时只该判"缺字段"，不能把整次导入炸掉。"""
    item = parse_provider_row(
        {"id": "x", "app_type": "claude", "name": "坏数据", "settings_config": "{not json"}
    )
    assert not item["importable"] and item["reason"]


# ---------- 优先级与范围 ----------
def test_failover_queue_members_rank_ahead_of_the_rest():
    rows = [
        _claude_row(id="q2", name="队列二", in_failover_queue=1, sort_index=1),
        _claude_row(id="loner", name="不在队列", base="https://c.example.com"),
        _openclaw_row(id="q1", name="队列一"),  # in_failover_queue=1, sort_index=0
    ]
    items = {i["name"]: i for i in parse_rows(rows)}
    assert items["队列一"]["priority"] == 200
    assert items["队列二"]["priority"] == 210
    assert items["不在队列"]["priority"] == 500


def test_imported_priorities_stay_behind_manual_configs():
    """导入项一律排在手工配置（默认 100）之后——导入不该抢用户已排好的转移次序。"""
    items = parse_rows([_claude_row(in_failover_queue=1)])
    assert min(i["priority"] for i in items) > 100


def test_app_types_narrowing_drops_rows_entirely():
    """被 app_types 收窄掉的条目连行都不出现（与"解析后判不可导入"是两回事）。"""
    rows = [_claude_row(), {"id": "c", "app_type": "codex", "name": "codex 条", "settings_config": "{}"}]
    assert [i["app_type"] for i in parse_rows(rows, ["claude"])] == ["claude"]
    assert {i["app_type"] for i in parse_rows(rows)} == {"claude", "codex"}
    assert set(SUPPORTED_APP_TYPES) == {"claude", "openclaw"}


# ---------- 掩码 ----------
def test_mask_key_never_reveals_the_tail():
    key = "sk-ant-api03-SECRETSECRETSECRET-tail"
    masked = mask_key(key)
    assert key not in masked
    assert "SECRET" not in masked and "tail" not in masked
    assert masked.startswith("sk-ant") and str(len(key)) in masked


def test_mask_key_handles_empty():
    assert mask_key(None) == "" and mask_key("  ") == ""


# ---------- 老版 config.json 的容错遍历 ----------
def test_legacy_json_walks_by_field_shape_not_schema_version():
    text = json.dumps(
        {
            "version": 3,
            "apps": {
                "claude": {
                    "providers": {
                        "a1": {
                            "id": "a1",
                            "name": "老中转",
                            "settingsConfig": {
                                "env": {
                                    "ANTHROPIC_BASE_URL": "https://old.example.com/v1",
                                    "ANTHROPIC_AUTH_TOKEN": "sk-old-1234567890",
                                    "ANTHROPIC_MODEL": "claude-opus-5",
                                }
                            },
                        }
                    }
                },
                "codex": {"providers": {"c1": {"id": "c1", "name": "老 codex", "settingsConfig": {}}}},
            },
        }
    )
    items = {i["name"]: i for i in parse_rows(parse_legacy_json(text))}
    assert items["老中转"]["app_type"] == "claude"
    assert items["老中转"]["base_url"] == "https://old.example.com", "/v1 也要剥"
    assert items["老中转"]["importable"]
    assert not items["老 codex"]["importable"]


def test_legacy_json_reads_env_hung_directly_on_the_node():
    """更老的形态没有 settings_config 这一层，env 直挂在供应商对象上。"""
    text = json.dumps(
        {
            "providers": [
                {
                    "name": "扁平形态",
                    "env": {
                        "ANTHROPIC_BASE_URL": "https://flat.example.com",
                        "ANTHROPIC_AUTH_TOKEN": "sk-flat-9999999999",
                        "ANTHROPIC_MODEL": "claude-sonnet-5",
                    },
                }
            ]
        }
    )
    items = parse_rows(parse_legacy_json(text))
    assert len(items) == 1 and items[0]["importable"]
    assert items[0]["base_url"] == "https://flat.example.com"


def test_legacy_json_does_not_mistake_models_entries_for_providers():
    """openclaw 的 models[] 里也是对象，认出供应商后就不该再往里钻。"""
    text = json.dumps(
        {
            "openclaw": {
                "p": {
                    "name": "网关",
                    "baseUrl": "https://ocw.example.com",
                    "apiKey": "sk-ocw-1111111111",
                    "api": "anthropic-messages",
                    "models": [{"id": "m1", "baseUrl": "https://nested.example.com", "apiKey": "x"}],
                }
            }
        }
    )
    rows = parse_legacy_json(text)
    assert len(rows) == 1, f"多认出了嵌套对象：{rows}"


def test_legacy_json_rejects_non_json_loudly():
    with pytest.raises(ValueError):
        parse_legacy_json("<html>not json</html>")


# ---------- 路径闸门（不校验就是任意文件读取 oracle） ----------
def test_path_rejects_non_whitelisted_suffix(tmp_path, monkeypatch):
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: tmp_path))
    secret = tmp_path / "id_rsa"
    secret.write_text("PRIVATE KEY")
    with pytest.raises(BadRequestError) as err:
        _ccswitch_path(str(secret))
    assert "只支持读取" in err.value.message


def test_path_rejects_files_outside_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    outside = tmp_path / "elsewhere.db"
    outside.write_bytes(b"")
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: home))
    with pytest.raises(BadRequestError) as err:
        _ccswitch_path(str(outside))
    assert "主目录" in err.value.message


def test_path_rejects_traversal_back_out_of_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "sub").mkdir(parents=True)
    escaped = tmp_path / "escaped.db"
    escaped.write_bytes(b"")
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: home))
    with pytest.raises(BadRequestError):
        _ccswitch_path(str(home / "sub" / ".." / ".." / "escaped.db"))


def test_path_rejects_directories(tmp_path, monkeypatch):
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: tmp_path))
    fake = tmp_path / "looks-like.db"
    fake.mkdir()
    with pytest.raises(BadRequestError) as err:
        _ccswitch_path(str(fake))
    assert "普通文件" in err.value.message


def test_path_accepts_a_real_db_under_home(tmp_path, monkeypatch):
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: tmp_path))
    real = tmp_path / ".cc-switch" / "cc-switch.db"
    real.parent.mkdir()
    real.write_bytes(b"")
    assert _ccswitch_path(str(real)) == real.resolve()


# ---------- 只读打开真库 ----------
def _make_fake_ccswitch_db(path, *, wal=False, proxy_enabled=1, master_enabled=0):
    conn = sqlite3.connect(path)
    if wal:
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        "CREATE TABLE providers (id TEXT, app_type TEXT, name TEXT, settings_config TEXT,"
        " website_url TEXT, meta TEXT, in_failover_queue INTEGER, sort_index INTEGER)"
    )
    conn.execute(
        "INSERT INTO providers (id, app_type, name, settings_config, meta, in_failover_queue, sort_index)"
        " VALUES (?,?,?,?,?,?,?)",
        ("p-1", "claude", "假中转", json.dumps({"env": {
            "ANTHROPIC_BASE_URL": "https://fake.example.com/v1",
            "ANTHROPIC_AUTH_TOKEN": "sk-fake-abcdef123456",
            "ANTHROPIC_MODEL": "claude-opus-5",
        }}), "{}", 1, 0),
    )
    conn.execute(
        "CREATE TABLE proxy_config (app_type TEXT, proxy_enabled INTEGER, listen_address TEXT,"
        " listen_port INTEGER, enabled INTEGER, auto_failover_enabled INTEGER)"
    )
    conn.execute(
        "INSERT INTO proxy_config VALUES (?,?,?,?,?,?)",
        ("claude", proxy_enabled, "127.0.0.1", 15721, master_enabled, 0),
    )
    conn.commit()
    conn.close()


def test_read_db_returns_rows_and_proxy(tmp_path):
    db = tmp_path / "cc-switch.db"
    _make_fake_ccswitch_db(db)
    rows, proxies = _read_ccswitch_db(db)
    assert len(rows) == 1 and rows[0]["app_type"] == "claude"
    assert "website_url" not in rows[0], "只取用得上的列，多余列不该带进来"
    items = parse_rows(rows)
    assert items[0]["base_url"] == "https://fake.example.com"
    assert len(proxies) == 1 and proxies[0]["listen_port"] == 15721


def test_read_db_does_not_modify_the_source_file(tmp_path):
    """一个字节都不能写它：cc-switch 是用户切模型的命门，而且它自己正跑着。"""
    db = tmp_path / "cc-switch.db"
    _make_fake_ccswitch_db(db, wal=True)
    before = db.read_bytes()
    _read_ccswitch_db(db)
    assert db.read_bytes() == before


def test_read_db_rejects_a_file_without_providers_table(tmp_path):
    db = tmp_path / "other.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE unrelated (x INTEGER)")
    conn.commit()
    conn.close()
    with pytest.raises(BadRequestError) as err:
        _read_ccswitch_db(db)
    assert "providers" in err.value.message


def test_read_db_tolerates_a_missing_proxy_config_table(tmp_path):
    """老版本没有 proxy_config：缺表不算错，只是没法拿它当底座。"""
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE providers (id TEXT, app_type TEXT, name TEXT, settings_config TEXT)")
    conn.commit()
    conn.close()
    rows, proxies = _read_ccswitch_db(db)
    assert rows == [] and proxies == []
    assert _ccswitch_proxy_view(proxies)["available"] is False


# ---------- 代理底座的开关判定 ----------
def test_proxy_view_needs_both_switches_on():
    """真机实测 proxy_enabled=1 而 enabled=0：只看前者会得出"代理是开的"这个错结论。"""
    off = _ccswitch_proxy_view(
        [{"app_type": "claude", "proxy_enabled": 1, "enabled": 0,
          "listen_address": "127.0.0.1", "listen_port": 15721}]
    )
    assert off["available"] and off["running"] is False
    assert "connect refused" in off["reason"]
    assert off["base_url"] == "http://127.0.0.1:15721"

    on = _ccswitch_proxy_view(
        [{"app_type": "claude", "proxy_enabled": 1, "enabled": 1,
          "listen_address": "127.0.0.1", "listen_port": 15721}]
    )
    assert on["running"] is True and on["reason"] == ""


def test_proxy_view_only_looks_at_the_claude_row():
    """代理按 app_type 分流上游，codex 那行开着也不代表 Anthropic 形态能用。"""
    view = _ccswitch_proxy_view(
        [{"app_type": "codex", "proxy_enabled": 1, "enabled": 1,
          "listen_address": "127.0.0.1", "listen_port": 15721}]
    )
    assert view["available"] is False


# ---------- 端点层：去重、掩码、收窄报数 ----------
@pytest_asyncio.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


def _legacy_payload(*, claude_name="官方中转", extra_apps=True) -> str:
    """一份"像真机"的老版 config.json：两条能导 + 两类不支持的。"""
    apps = {
        "claude": {
            "providers": {
                "a1": {
                    "id": "a1",
                    "name": claude_name,
                    "settingsConfig": {
                        "env": {
                            "ANTHROPIC_BASE_URL": "https://relay.example.com/v1",
                            "ANTHROPIC_AUTH_TOKEN": "sk-ant-VERIFYSECRET-0001",
                            "ANTHROPIC_MODEL": "claude-opus-5",
                        }
                    },
                }
            }
        },
        "openclaw": {
            "providers": {
                "o1": {
                    "id": "o1",
                    "name": "openclaw 网关",
                    "settingsConfig": {
                        "baseUrl": "https://ocw.example.com",
                        "apiKey": "sk-ocw-VERIFYSECRET-0002",
                        "api": "anthropic-messages",
                        "models": [{"id": "claude-sonnet-5"}],
                    },
                }
            }
        },
    }
    if extra_apps:
        apps["codex"] = {"providers": {"c1": {"id": "c1", "name": "codex 条", "settingsConfig": {}}}}
        apps["gemini"] = {"providers": {"g1": {"id": "g1", "name": "gemini 条", "settingsConfig": {}}}}
    return json.dumps({"apps": apps})


async def _do_import(session, **kw):
    payload = {"source": "json", "content": _legacy_payload(), **kw}
    return await import_llm_configs_from_ccswitch(CCSwitchImportIn(**payload), None, session)


@pytest.mark.asyncio
async def test_preview_counts_and_reports_narrowed_app_types(session):
    """codex/gemini 被收窄掉时必须报个数——静默少列会被当成"平台读漏了"。"""
    out = await _do_import(session)
    data = out["data"]
    assert data["counts"]["total"] == 2, "只列 claude + openclaw"
    assert data["counts"]["new"] == 2
    assert data["skipped_app_types"] == {"codex": 1, "gemini": 1}
    assert data["app_types"] == list(SUPPORTED_APP_TYPES)


@pytest.mark.asyncio
async def test_no_response_branch_ever_carries_the_plaintext_key(session):
    """预览与落库两条分支都整体 dump 一遍：只要出现明文片段就算泄漏。

    这条盯的是"以后有人顺手把 api_key 加进返回体"——掩码函数自己的单测拦不住那种改动。
    """
    preview = json.dumps(await _do_import(session), ensure_ascii=False)
    done = json.dumps(
        await _do_import(session, dry_run=False, selected=["a1@claude", "o1@openclaw"]),
        ensure_ascii=False,
    )
    for blob in (preview, done):
        assert "VERIFYSECRET" not in blob
        assert "sk-ant-VERIFYSECRET-0001" not in blob
    assert "sk-ant…" in preview, "掩码本身要在，否则这条断言可能只是因为整段都没渲染"

    # 凭证只该躺在库里且应为密文；服务层负责兼容读取历史明文。
    keys = {c.api_key for c in (await session.execute(select(LLMConfig))).scalars()}
    assert "sk-ant-VERIFYSECRET-0001" not in keys
    assert all(key.startswith("gAAAA") for key in keys if key)
    from app.services.llm_credentials import read_api_key

    assert "sk-ant-VERIFYSECRET-0001" in {read_api_key(key) for key in keys}


@pytest.mark.asyncio
async def test_second_import_finds_them_existing_and_creates_nothing(session):
    """重复导入不能生出孪生配置——故障转移链上多一个重复节点会白等一轮超时。"""
    first = await _do_import(session, dry_run=False, selected=["a1@claude", "o1@openclaw"])
    assert first["data"]["counts"]["imported"] == 2

    again = await _do_import(session, dry_run=False, selected=["a1@claude", "o1@openclaw"])
    assert again["data"]["counts"]["imported"] == 0
    assert again["data"]["counts"]["exists"] == 2
    assert len((await session.execute(select(LLMConfig))).scalars().all()) == 2


@pytest.mark.asyncio
async def test_rename_in_ccswitch_still_dedupes_by_source_ref(session):
    """在 cc-switch 里改个备注名就重新导进来一条同地址同 Key 的孪生配置——按 ref 去重挡住。"""
    await _do_import(session, dry_run=False, selected=["a1@claude"])
    renamed = json.dumps({"apps": json.loads(_legacy_payload(claude_name="改了个名"))["apps"]})
    out = await import_llm_configs_from_ccswitch(
        CCSwitchImportIn(source="json", content=renamed), None, session
    )
    hit = next(i for i in out["data"]["items"] if i["ref"] == "a1@claude")
    assert hit["status"] == "exists" and hit["existing_id"] is not None


@pytest.mark.asyncio
async def test_import_does_not_touch_the_existing_default(session):
    """导入不该抢默认项：默认用哪个模型是用户的选择，不是导入的副作用。"""
    manual = LLMConfig(
        name="手工配的", provider="deepseek", model="deepseek-chat",
        api_key="k", base_url="https://api.deepseek.com/v1", is_default=True, priority=100,
    )
    session.add(manual)
    await session.flush()

    await _do_import(session, dry_run=False, selected=["a1@claude", "o1@openclaw"])
    rows = list((await session.execute(select(LLMConfig))).scalars().all())
    defaults = [c.name for c in rows if c.is_default]
    assert defaults == ["手工配的"]
    imported = [c for c in rows if c.source == "cc-switch"]
    assert len(imported) == 2
    assert all(c.priority > manual.priority for c in imported), "导入项要排在手工配置之后"
    assert {c.source_ref for c in imported} == {"a1@claude", "o1@openclaw"}


@pytest.mark.asyncio
async def test_executing_without_selection_is_refused(session):
    """selected 为空还 dry_run=False：宁可报错，也不能"什么都没导"却回一句成功。"""
    with pytest.raises(BadRequestError) as err:
        await _do_import(session, dry_run=False, selected=[])
    assert "selected" in err.value.message


@pytest.mark.asyncio
async def test_include_proxy_without_a_readable_proxy_config_is_refused(session):
    """走 JSON 源时读不到 proxy_config，此时勾了"加入代理"必须明确报错。

    不报错的话会凭空造出一条指向 127.0.0.1 的配置，调用时只显示「模型调用失败」。
    """
    with pytest.raises(BadRequestError) as err:
        await _do_import(session, dry_run=False, selected=["a1@claude"], include_proxy=True)
    assert "代理" in err.value.message


@pytest.mark.asyncio
async def test_bad_source_and_conflict_values_are_rejected(session):
    for kw, keyword in (({"source": "ftp"}, "source"), ({"on_conflict": "merge"}, "on_conflict")):
        with pytest.raises(BadRequestError) as err:
            await _do_import(session, **kw)
        assert keyword in err.value.message
