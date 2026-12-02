import zipfile
from pathlib import Path

import pytest

from clearance import deploy
from clearance.prompts import ROLE_PROMPTS

INFRA = Path(deploy.INFRA)


def test_lambda_zip_contains_package_policy_kb_and_sqlglot(tmp_path, monkeypatch):
    def fake_run(cmd, **kw):  # avoid network: emulate `pip install --target` with stub packages
        assert "--platform" in cmd and "manylinux2014_x86_64" in cmd and "duckdb" in cmd and "pydantic" in cmd  # Lambda-compatible wheels
        target = Path(cmd[cmd.index("--target") + 1])
        for pkg in ("sqlglot", "duckdb", "pydantic"):
            (target / pkg).mkdir()
            (target / pkg / "__init__.py").write_text("")
    monkeypatch.setattr(deploy.subprocess, "run", fake_run)
    z = deploy.build_lambda_zip(tmp_path)
    names = set(zipfile.ZipFile(z).namelist())
    assert "clearance/handlers/api.py" in names and "clearance/policy.json" in names
    assert "clearance/kb/data_use_policy.md" in names and "sqlglot/__init__.py" in names
    assert not any("samples" in n or "__pycache__" in n for n in names) and z.name.startswith("clearance-lambda-")


@pytest.mark.parametrize("path", ["data.yaml", "agents.yaml", "app.yaml", "optional/knowledge.yaml"])
def test_templates_exist_and_are_yaml_like(path):
    text = (INFRA / path).read_text()
    assert text.startswith("AWSTemplateFormatVersion") and "Resources:" in text


def test_prompts_fit_cloudformation_parameter_limit_and_match_template_parameters():
    agents = (INFRA / "agents.yaml").read_text()
    for role, text in ROLE_PROMPTS.items():
        assert len(text.encode()) < 4096 and f"{role.capitalize()}Prompt:" in agents


def test_every_harness_sets_an_explicit_model():
    agents = (INFRA / "agents.yaml").read_text()
    assert agents.count("AWS::BedrockAgentCore::Harness") == 4 and agents.count("BedrockModelConfig") == 4


def test_harness_names_have_no_hyphens():
    import re
    for n in re.findall(r"HarnessName: (\S+)", (INFRA / "agents.yaml").read_text()):
        assert re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,39}", n)


def test_no_template_creates_cognito_resources():
    for f in INFRA.rglob("*.yaml"):
        assert "AWS::Cognito::" not in f.read_text(), f.name  # CloudFormation tags resources; Cognito tagging may be denied


class FakeIdp:
    def __init__(self):
        self.pools, self.clients, self.groups, self.creates = {}, [], set(), 0

    def get_paginator(self, name):
        outer = self
        return type("P", (), {"paginate": lambda self, **k: [{"UserPools": [{"Id": i, "Name": n} for i, n in outer.pools.items()]}]})()

    def create_user_pool(self, PoolName, **kw):
        self.creates += 1
        self.pools["pool-1"] = PoolName
        return {"UserPool": {"Id": "pool-1"}}

    def list_user_pool_clients(self, UserPoolId, MaxResults):
        return {"UserPoolClients": [{"ClientId": c, "ClientName": n} for c, n in self.clients]}

    def create_user_pool_client(self, UserPoolId, ClientName, **kw):
        self.creates += 1
        self.clients.append(("client-1", ClientName))
        return {"UserPoolClient": {"ClientId": "client-1"}}

    def list_groups(self, UserPoolId):
        return {"Groups": [{"GroupName": g} for g in self.groups]}

    def create_group(self, UserPoolId, GroupName):
        self.creates += 1
        self.groups.add(GroupName)

    def describe_user_pool(self, UserPoolId):
        return {"UserPool": {"Arn": "arn:aws:cognito-idp:us-east-1:1:userpool/pool-1"}}


def test_ensure_identity_creates_once_and_is_idempotent():
    idp = FakeIdp()
    first = deploy.ensure_identity("us-east-1", "clearance", idp=idp)
    created = idp.creates
    second = deploy.ensure_identity("us-east-1", "clearance", idp=idp)
    assert first == second == {"UserPoolId": "pool-1", "UserPoolArn": "arn:aws:cognito-idp:us-east-1:1:userpool/pool-1", "UserPoolClientId": "client-1"}
    assert created == 4 and idp.creates == 4 and idp.groups == {"analyst", "steward"}


def test_force_delete_retains_resources_the_account_refuses_to_delete():
    class Waiter:
        def __init__(self, cf):
            self.cf = cf

        def wait(self, StackName):
            from botocore.exceptions import WaiterError
            if not self.cf.retained:
                self.cf.status = "DELETE_FAILED"
                raise WaiterError("x", "failed", {}, {})
            self.cf.status = None

    class CF:
        status, retained, calls = "ROLLBACK_FAILED", None, []

        def describe_stacks(self, StackName):
            if self.status is None:
                from botocore.exceptions import ClientError
                raise ClientError({"Error": {"Code": "ValidationError"}}, "DescribeStacks")
            return {"Stacks": [{"StackStatus": self.status}]}

        def list_stack_resources(self, StackName):
            return {"StackResourceSummaries": [{"LogicalResourceId": "Database", "ResourceStatus": "DELETE_FAILED"},
                                               {"LogicalResourceId": "Bucket", "ResourceStatus": "DELETE_COMPLETE"}]}

        def delete_stack(self, StackName, RetainResources=None):
            self.retained = RetainResources
            self.calls.append(RetainResources)

        def get_waiter(self, name):
            return Waiter(self)
    cf = CF()
    deploy.delete_stack_force(cf, "s")
    assert cf.retained == ["Database"] and cf.status is None


class UserIdp:
    def __init__(self, deny_set_password=False, deny_group=False):
        self.users, self.calls, self.deny_pw, self.deny_group = set(), [], deny_set_password, deny_group

    def _deny(self, op):
        from botocore.exceptions import ClientError
        return ClientError({"Error": {"Code": "AccessDeniedException"}}, op)

    def admin_create_user(self, UserPoolId, Username, **kw):
        from botocore.exceptions import ClientError
        if Username in self.users:
            raise ClientError({"Error": {"Code": "UsernameExistsException"}}, "AdminCreateUser")
        self.users.add(Username)

    def admin_set_user_password(self, **kw):
        if self.deny_pw:
            raise self._deny("AdminSetUserPassword")
        self.calls.append(("pw", kw["Username"], kw["Permanent"]))

    def admin_add_user_to_group(self, **kw):
        if self.deny_group:
            raise self._deny("AdminAddUserToGroup")
        self.calls.append(("group", kw["GroupName"]))


STATE = {"region": "us-east-1", "identity": {"UserPoolId": "p"}}


def test_create_user_is_idempotent_and_repairs_existing_users():
    idp = UserIdp()
    assert deploy.create_user(STATE, "analyst1", "Clearance#2026Demo", "analyst", idp=idp).startswith("created")
    assert "already existed" in deploy.create_user(STATE, "analyst1", "Clearance#2026Demo", "analyst", idp=idp)
    assert ("pw", "analyst1", True) in idp.calls and idp.calls.count(("group", "analyst")) == 2


def test_create_user_tolerates_denied_admin_set_password_and_group():
    idp = UserIdp(deny_set_password=True, deny_group=True)
    out = deploy.create_user(STATE, "steward1", "Clearance#2026Demo", "steward", idp=idp)
    assert "set at first sign-in" in out and "WARNING" in out and idp.calls == []


def test_worker_may_invoke_harnesses_via_the_runtime_action():
    """The first real call failed with AccessDenied on bedrock-agentcore:InvokeAgentRuntime: InvokeHarness is authorized by it."""
    app = (INFRA / "app.yaml").read_text()
    assert "bedrock-agentcore:InvokeAgentRuntime" in app and "bedrock-agentcore:InvokeHarness" in app
