"""Offline plumbing proofs only: no AWS credentials or cloud calls."""

import json
from dataclasses import asdict

import pytest

from shop_voice import provider, workflow


def runtime_api():
    from shop_voice import runtime_provider

    return runtime_provider


def test_bind_roundtrip_private_and_immutable(tmp_path):
    api = runtime_api()
    config = provider.ProviderConfig(mode="bedrock", aws_profile="private-operator")
    assert api.bind_runtime_provider(tmp_path, config) == config
    assert api.load_runtime_provider(tmp_path) == config
    assert api.bind_runtime_provider(tmp_path, config) == config
    assert (tmp_path / "provider.json").stat().st_mode & 0o777 == 0o600
    assert "private-operator" not in json.dumps(config.public_metadata())
    with pytest.raises(ValueError, match="mismatch"):
        api.bind_runtime_provider(tmp_path, provider.ProviderConfig())
    assert api.load_runtime_provider(tmp_path) == config


@pytest.mark.parametrize("field", ["mode", "model_id", "aws_region", "aws_profile"])
def test_missing_bound_field_refused(tmp_path, field):
    api = runtime_api()
    data = asdict(provider.ProviderConfig())
    del data[field]
    (tmp_path / "provider.json").write_text(json.dumps(data))
    with pytest.raises(ValueError):
        api.load_runtime_provider(tmp_path)


@pytest.mark.parametrize("extra", ["budget", "provider", "credentials", "model"])
def test_extra_bound_field_refused(tmp_path, extra):
    api = runtime_api()
    (tmp_path / "provider.json").write_text(
        json.dumps({**asdict(provider.ProviderConfig()), extra: 1})
    )
    with pytest.raises(ValueError):
        api.load_runtime_provider(tmp_path)


def test_missing_binding_never_defaults(tmp_path):
    with pytest.raises(ValueError, match="Missing"):
        runtime_api().load_runtime_provider(tmp_path)


def test_duplicate_binding_fields_refused(tmp_path):
    (tmp_path / "provider.json").write_text(
        '{"mode":"bedrock","mode":"offline","model_id":null,"aws_region":null,"aws_profile":null}'
    )
    with pytest.raises(ValueError):
        runtime_api().load_runtime_provider(tmp_path)


def test_checkpoint_configuration_mapping():
    api = runtime_api()
    assert api.workflow_config(provider.ProviderConfig()) == {
        "provider": workflow.WORKFLOW_PROVIDER,
        "model_id": workflow.WORKFLOW_MODEL_ID,
        "aws_region": None,
        "aws_profile": None,
    }
    config = provider.ProviderConfig(mode="bedrock")
    assert api.workflow_config(config) == {
        "provider": workflow.BEDROCK_WORKFLOW_PROVIDER,
        "model_id": config.model_id,
        "aws_region": config.aws_region,
        "aws_profile": None,
    }


@pytest.mark.parametrize("profile", [None, "private-operator"])
def test_workflow_model_uses_optional_profile_without_cloud(monkeypatch, profile):
    calls = []
    monkeypatch.setattr(workflow.boto3, "Session", lambda **kw: calls.append(kw) or "fake-session")
    monkeypatch.setattr(workflow, "BedrockModel", lambda **kw: kw)
    model = workflow._configured_model(
        provider=workflow.BEDROCK_WORKFLOW_PROVIDER,
        model_id=workflow.BEDROCK_MODEL_ID,
        aws_region="us-east-1",
        aws_profile=profile,
    )
    assert calls == [{"region_name": "us-east-1", **({"profile_name": profile} if profile else {})}]
    assert model["boto_session"] == "fake-session"
    assert model["boto_client_config"].retries["total_max_attempts"] == 1
    assert model["boto_client_config"].read_timeout <= 30


@pytest.mark.parametrize("bad", [{"aws_profile": ""}, {"aws_region": "bad"}, {"model_id": ""}])
def test_workflow_config_refused_before_credential_discovery(monkeypatch, bad):
    calls = []
    monkeypatch.setattr(workflow.boto3, "Session", lambda **kw: calls.append(kw))
    monkeypatch.setattr(workflow, "BedrockModel", lambda **kw: object())
    kwargs = {
        "provider": workflow.BEDROCK_WORKFLOW_PROVIDER,
        "model_id": workflow.BEDROCK_MODEL_ID,
        "aws_region": "us-east-1",
        "aws_profile": None,
    }
    with pytest.raises(ValueError):
        workflow._configured_model(**{**kwargs, **bad})
    assert calls == []


def test_existing_checkpoint_must_match_before_binding(tmp_path):
    api = runtime_api()
    workflow.run_workflow(tmp_path)
    with pytest.raises(ValueError, match="mismatch"):
        api.bind_runtime_provider(tmp_path, provider.ProviderConfig(mode="bedrock"))
    assert not (tmp_path / "provider.json").exists()
    assert (
        api.bind_runtime_provider(tmp_path, provider.ProviderConfig()) == provider.ProviderConfig()
    )


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_offline_fake_sdk_prepare_resume_normal_chain(tmp_path, monkeypatch, decision):
    api = runtime_api()
    config = provider.ProviderConfig(mode="bedrock")
    api.bind_runtime_provider(tmp_path, config)
    session_calls = []
    monkeypatch.setattr(
        workflow.boto3, "Session", lambda **kw: session_calls.append(kw) or object()
    )
    monkeypatch.setattr(
        workflow,
        "BedrockModel",
        lambda **kw: workflow.DeterministicWorkflowModel(workflow.rush_order_extraction()),
    )
    kwargs = api.workflow_config(api.load_runtime_provider(tmp_path))
    cp = workflow.run_workflow(tmp_path, **kwargs)
    assert {k: cp[k] for k in kwargs} == kwargs
    with pytest.raises(ValueError, match="configuration"):
        workflow.resume_workflow(
            tmp_path,
            decision,
            session_id=cp["session_id"],
            proposal_hash=cp["proposal_hash"],
            **{**kwargs, "aws_profile": "different"},
        )
    assert len(session_calls) == 1
    result = workflow.resume_workflow(
        tmp_path, decision, session_id=cp["session_id"], proposal_hash=cp["proposal_hash"], **kwargs
    )
    assert result["status"] == ("applied" if decision == "approve" else "rejected")
    assert session_calls == [{"region_name": "us-east-1"}] * 2


@pytest.mark.parametrize(
    "text", ["Can we do 12 polos by Tuesday", "Create an order for caps", "cancel"]
)
def test_existing_offline_conversation_binding_is_atomic(tmp_path, text):
    from test_conversation_service import create, send

    from shop_voice.conversation_workflow import ConversationWorkflow

    app = ConversationWorkflow(tmp_path)
    first = create(app.coordinator)
    send(app.coordinator, first, text)
    before = (tmp_path / "shop.db").read_bytes()
    with pytest.raises(ValueError, match="mismatch"):
        runtime_api().bind_runtime_provider(tmp_path, provider.ProviderConfig(mode="bedrock"))
    assert not (tmp_path / "provider.json").exists()
    assert (tmp_path / "shop.db").read_bytes() == before
    runtime_api().bind_runtime_provider(tmp_path, provider.ProviderConfig())
    assert (tmp_path / "shop.db").read_bytes() == before


@pytest.mark.parametrize("mode", [None, "invalid", 1])
def test_malformed_conversation_mode_refuses_binding(tmp_path, mode):
    import sqlite3

    from test_conversation_service import create

    from shop_voice.conversation_workflow import ConversationWorkflow

    app = ConversationWorkflow(tmp_path)
    create(app.coordinator)
    with sqlite3.connect(tmp_path / "shop.db") as db:
        raw = json.loads(db.execute("SELECT payload FROM conversations").fetchone()[0])
        raw["conversation"]["mode"] = mode
        db.execute("UPDATE conversations SET payload=?", (json.dumps(raw),))
    before = (tmp_path / "shop.db").read_bytes()
    with pytest.raises(ValueError):
        runtime_api().bind_runtime_provider(tmp_path, provider.ProviderConfig())
    assert not (tmp_path / "provider.json").exists()
    assert (tmp_path / "shop.db").read_bytes() == before


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_terminal_session_binding_checked_without_config_file(tmp_path, decision):
    cp = workflow.run_workflow(tmp_path)
    workflow.resume_workflow(
        tmp_path, decision, session_id=cp["session_id"], proposal_hash=cp["proposal_hash"]
    )
    before = (tmp_path / "shop.db").read_bytes()
    with pytest.raises(ValueError, match="mismatch"):
        runtime_api().bind_runtime_provider(tmp_path, provider.ProviderConfig(mode="bedrock"))
    assert not (tmp_path / "provider.json").exists()
    assert (tmp_path / "shop.db").read_bytes() == before
